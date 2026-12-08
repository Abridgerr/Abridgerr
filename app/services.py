"""
services.py -- the processes abridgerr runs next to itself in its container,
supervised the way the Servarr wiki's systemd units run Radarr and Sonarr
(Restart=on-failure, TimeoutStopSec=20):

- Radarr and/or Sonarr (whichever has its *_URL set), installed per their
  official Linux guides (/opt/Radarr, /opt/Sonarr), with their data in
  /config/radarr and /config/sonarr and the server settings they need pinned
  through their own environment-variable overrides: each listens only inside
  the container, under its URL base (/radarr, /sonarr), with abridgerr's API
  key.
- nginx, the only thing listening on the public port: it serves each app at
  its URL base (WebSockets included) and refuses changes to the parts
  abridgerr manages -- indexers, download clients, custom formats -- with an
  error in the apps' own validation format, so their UI shows it inline.
  abridgerr talks to them directly, so it's never blocked.
"""
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

PUBLIC_PORT = int(os.environ.get("ABRIDGERR_PORT", 5656))       # nginx: what users browse
API_PORT = int(os.environ.get("ABRIDGERR_API_PORT", 8366))      # abridgerr's mocks, internal only
STOP_TIMEOUT = 20

# kind -> how that app is installed and served inside the container.
APPS = {
    "radarr": {"name": "Radarr", "bin": "/opt/Radarr/Radarr", "data": "/config/radarr", "base": "/radarr",
               "port": int(os.environ.get("ABRIDGERR_RADARR_PORT", 7879)), "env": "RADARR"},
    "sonarr": {"name": "Sonarr", "bin": "/opt/Sonarr/Sonarr", "data": "/config/sonarr", "base": "/sonarr",
               "port": int(os.environ.get("ABRIDGERR_SONARR_PORT", 8990)), "env": "SONARR"},
}

# Resources abridgerr provisions and owns in its apps: only it may change them.
LOCKED_RESOURCES = ("downloadclient", "indexer", "customformat")
# Typographic apostrophe: the message goes inside a single-quoted nginx string.
LOCKED_MESSAGE = ("abridgerr manages indexers, download clients and custom formats in this instance; "
                  "they can’t be changed here.")


def log(msg):
    print(f"[services] {msg}", flush=True)


def app_url(kind):
    app = APPS[kind]
    return f"http://127.0.0.1:{app['port']}{app['base']}"


class Service:
    """One supervised child process: restarted with growing backoff if it
    exits on its own, stopped with SIGTERM (then SIGKILL) on shutdown."""

    def __init__(self, name, cmd, env=None):
        self.name, self.cmd, self.env = name, cmd, env
        self.proc = None
        self.stopping = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        backoff = 2
        while not self.stopping.is_set():
            started = time.monotonic()
            log(f"starting {self.name}")
            self.proc = subprocess.Popen(self.cmd, env={**os.environ, **(self.env or {})})
            code = self.proc.wait()
            if self.stopping.is_set():
                return
            # A run that lasted a while resets the backoff; quick crashes back off up to a minute.
            backoff = 2 if time.monotonic() - started > 60 else min(backoff * 2, 60)
            log(f"[!] {self.name} exited with code {code} -- restarting in {backoff}s")
            self.stopping.wait(backoff)

    def stop(self):
        self.stopping.set()
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            log(f"[!] {self.name} didn't stop within {STOP_TIMEOUT}s -- killing it")
            proc.kill()


def app_service(kind, api_key):
    app = APPS[kind]
    data = Path(app["data"])
    data.mkdir(parents=True, exist_ok=True)
    p = app["env"]
    env = {
        # The app's own config overrides (<APP>__<SECTION>__<KEY>), applied on every start.
        f"{p}__SERVER__PORT": str(app["port"]),
        f"{p}__SERVER__BINDADDRESS": "127.0.0.1",
        f"{p}__SERVER__URLBASE": app["base"],
        f"{p}__AUTH__APIKEY": api_key,
        f"{p}__UPDATE__MECHANISM": "Docker",   # updated by updating the image, not in-app
        "HOME": str(data),
    }
    return Service(app["name"], [app["bin"], "-nobrowser", f"-data={data}"], env)


def nginx_config(kinds):
    locked = "|".join(LOCKED_RESOURCES)
    blocks = []
    for kind in kinds:
        app = APPS[kind]
        proxy = (f"proxy_pass http://127.0.0.1:{app['port']};\n"
                 "            proxy_http_version 1.1;\n"
                 "            proxy_set_header Upgrade $http_upgrade;\n"
                 "            proxy_set_header Connection $connection_upgrade;\n"
                 # $http_host keeps the port (and a reverse proxy's hostname): the
                 # apps build their redirects, e.g. to their login page, from it.
                 "            proxy_set_header Host $http_host;\n"
                 "            proxy_set_header X-Forwarded-For $remote_addr;\n"
                 "            proxy_set_header X-Forwarded-Proto $forwarded_proto;\n"
                 "            proxy_set_header X-Forwarded-Host $http_host;\n"
                 "            proxy_read_timeout 1h;\n"
                 "            proxy_buffering off;")
        blocks.append(f"""
        location ~ ^{app['base']}/api/v3/({locked})(/|$) {{
            default_type application/json;
            if ($request_method !~ ^(GET|HEAD|OPTIONS)$) {{
                return 400 '[{{"propertyName":"","errorMessage":"{LOCKED_MESSAGE}","severity":"error"}}]';
            }}
            {proxy}
        }}
        location {app['base']} {{
            {proxy}
        }}""")
    home = APPS[kinds[0]]["base"]   # / goes to the first enabled app (Radarr if both)
    return f"""
worker_processes 1;
pid /tmp/nginx.pid;
error_log stderr warn;
daemon off;
events {{}}
http {{
    access_log off;
    client_body_temp_path /tmp/nginx-body;
    proxy_temp_path /tmp/nginx-proxy;
    fastcgi_temp_path /tmp/nginx-fastcgi;
    uwsgi_temp_path /tmp/nginx-uwsgi;
    scgi_temp_path /tmp/nginx-scgi;
    client_max_body_size 0;
    # Relative redirects, so they work behind any reverse proxy / hostname.
    absolute_redirect off;
    charset utf-8;
    map $http_upgrade $connection_upgrade {{ default upgrade; '' close; }}
    # Keep https from a reverse proxy in front of us, so the apps' redirects stay on it.
    map $http_x_forwarded_proto $forwarded_proto {{ default $http_x_forwarded_proto; '' $scheme; }}
    server {{
        listen {PUBLIC_PORT};
        location = / {{ return 302 {home}/; }}{"".join(blocks)}
    }}
}}
"""


def nginx_service(kinds):
    conf = Path("/tmp/nginx.conf")
    conf.write_text(nginx_config(kinds))
    return Service("nginx", ["nginx", "-e", "stderr", "-c", str(conf)])


def start_all(api_key, kinds):
    """kinds: the enabled apps, e.g. ["radarr", "sonarr"]."""
    services = [app_service(kind, api_key) for kind in kinds] + [nginx_service(kinds)]
    for s in services:
        s.start()
    return services


def stop_all(services):
    for s in services:
        s.stop()
