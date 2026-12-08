"""
arrlog.py -- abridgerr's logs, written into the abridged Radarr/Sonarr
instance's own logs folder in its own format, so they show up under that
instance's System -> Log Files right next to radarr.txt/radarr.debug.txt.

Mirrors that instance's conventions rather than inventing new ones:
- abridgerr.txt gets Info and above (each job's lifecycle, abridge.py's
  summary, the tail of its output on failure); abridgerr.debug.txt gets
  everything, including abridge.py's full output as it runs -- but only
  while the instance's own Log Level (Settings -> General) is Debug or
  Trace, just as radarr.debug.txt is;
- lines look like "2026-09-27 10:40:32.2|Info|abridgerr|message";
- each file rolls over at the instance's own log size limit, keeping
  MAX_ARCHIVES old ones (abridgerr.0.txt newest).
"""
import threading
import time
from pathlib import Path

MAX_ARCHIVES = 50  # same as Radarr/Sonarr's own log files
_DEBUG_LEVELS = {"debug", "trace"}


class ArrLog:
    def __init__(self, folder, client):
        self.folder = Path(folder)
        self.client = client
        self.lock = threading.Lock()
        self._settings = ("info", 1)
        self._settings_checked = 0.0

    def _refresh_settings(self):
        # The instance's Log Level / size limit can be changed at any time
        # in its UI; re-read them at most once a minute.
        if time.monotonic() - self._settings_checked < 60:
            return
        self._settings_checked = time.monotonic()
        try:
            host = self.client.request("/config/host")
            self._settings = (str(host.get("logLevel") or "info").lower(), int(host.get("logSizeLimit") or 1))
        except Exception:
            pass  # keep the last known settings

    @property
    def debug_enabled(self):
        with self.lock:
            self._refresh_settings()
            return self._settings[0] in _DEBUG_LEVELS

    def _write(self, name, lines):
        path = self.folder / f"{name}.txt"
        limit = self._settings[1] * 1024 * 1024
        if path.exists() and path.stat().st_size >= limit:
            oldest = self.folder / f"{name}.{MAX_ARCHIVES - 1}.txt"
            oldest.unlink(missing_ok=True)
            for i in range(MAX_ARCHIVES - 2, -1, -1):
                archived = self.folder / f"{name}.{i}.txt"
                if archived.exists():
                    archived.rename(self.folder / f"{name}.{i + 1}.txt")
            path.rename(self.folder / f"{name}.0.txt")
        with path.open("a", encoding="utf-8") as f:
            f.writelines(lines)

    def log(self, level, message, component="abridgerr"):
        """level: Trace/Debug/Info/Warn/Error, as in Radarr/Sonarr's own
        logs. A multi-line message becomes one line per line, each with its
        own prefix, so the Log Files viewer shows every one of them."""
        now = time.time()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 10)}"
        lines = [f"{stamp}|{level}|{component}|{line}\n" for line in message.rstrip("\n").split("\n")]
        with self.lock:
            self._refresh_settings()
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                if level not in ("Trace", "Debug"):
                    self._write("abridgerr", lines)
                if self._settings[0] in _DEBUG_LEVELS:
                    self._write("abridgerr.debug", lines)
            except OSError as e:
                print(f"[arrlog] [!] Couldn't write to {self.folder}: {e}", flush=True)

    def info(self, message):
        self.log("Info", message)

    def warn(self, message):
        self.log("Warn", message)

    def error(self, message):
        self.log("Error", message)

    def debug(self, message, component="abridgerr"):
        self.log("Debug", message, component)
