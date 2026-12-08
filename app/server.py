#!/usr/bin/env python3
"""
server.py -- abridgerr's entrypoint: a fake Newznab indexer + a fake SABnzbd
download client (+ a mock Radarr API for its import list), all backed by
abridge.py, for abridgerr's own built-in "abridged" Radarr (see services.py)
to use as if they were real ones.

The flow, for a movie:
1. The abridged Radarr searches our indexer for a movie (by tmdbid), or
   polls its RSS feed. We look the same movie up in the SOURCE Radarr (the
   user's real library): if it has a file, we return exactly one release
   for it, titled after the source's own quality so Radarr's parser and
   quality profile see something normal.
2. Radarr grabs it: fetches the .nzb from us (a stub whose <meta> carries
   the job details) and hands it to our SABnzbd API.
3. The job runs abridge.py; its progress shows in Radarr's Activity queue.
4. On success the history entry points at the finished file and Radarr
   imports it like any completed download. On failure the history entry
   carries abridge.py's error as SABnzbd's fail_message, so Radarr's own
   failed-download handling kicks in (marked failed, release blocklisted).

Nothing is requested here directly: requesting is just adding the title to
the abridged instance (by hand, via Seerr, via an import list, ...).
"""
import base64
import json
import os
import secrets
import shlex
import signal
import sys
import threading
import time
from email.utils import formatdate
from pathlib import Path, PurePosixPath
from xml.sax.saxutils import escape

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

import arr
import services
from arrlog import ArrLog
from jobs import JobStore

SAB_VERSION = "4.3.3"
ENCODER_CHOICES = {"auto", "qsv", "vaapi", "nvenc", "cpu"}
VIDEO_CODEC_CHOICES = {"h264", "hevc"}
NZB_NS = "http://www.newzbin.com/DTD/2003/nzb"


def log(msg):
    print(f"[server] {msg}", flush=True)


# --- configuration -----------------------------------------------------------

def load_config():
    config_dir = Path(os.environ.get("ABRIDGERR_CONFIG_DIR", "/config"))
    if (config_dir / "config.json").exists():
        log(f"[!] {config_dir / 'config.json'} is no longer read -- abridgerr is configured through "
            "environment variables now (DOWNLOADS_FOLDER, MIN_FREE_GB, RADARR_ROOT_FOLDER, ...).")

    encoder = os.environ.get("ENCODER", "auto")
    video_codec = os.environ.get("VIDEO_CODEC", "h264")
    if encoder not in ENCODER_CHOICES:
        sys.exit(f"ENCODER={encoder!r} is not one of {sorted(ENCODER_CHOICES)}.")
    if video_codec not in VIDEO_CODEC_CHOICES:
        sys.exit(f"VIDEO_CODEC={video_codec!r} is not one of {sorted(VIDEO_CODEC_CHOICES)}.")

    api_key = os.environ.get("ABRIDGERR_API_KEY")
    if not api_key:
        key_path = config_dir / "api_key"
        if not key_path.exists():
            key_path.write_text(secrets.token_hex(16))
        api_key = key_path.read_text().strip()

    downloads = os.environ.get("DOWNLOADS_FOLDER")
    if not downloads:
        sys.exit("DOWNLOADS_FOLDER must be set (the folder finished jobs are handed over from).")
    try:
        min_free_gb = float(os.environ.get("MIN_FREE_GB") or 0)
    except ValueError:
        sys.exit(f"MIN_FREE_GB={os.environ['MIN_FREE_GB']!r} isn't a number.")

    kinds = {}
    for kind, env, name in (("radarr", "RADARR", "Radarr"), ("sonarr", "SONARR", "Sonarr")):
        # Setting an app's URL is what enables it.
        if not os.environ.get(f"{env}_URL"):
            continue
        missing = [v for v in (f"{env}_API_KEY", f"{env}_ROOT_FOLDER") if not os.environ.get(v)]
        if missing:
            sys.exit(f"{env}_URL is set, so {' and '.join(missing)} must be set too.")
        try:
            extra_args = shlex.split(os.environ.get(f"{env}_EXTRA_ARGS", ""))
        except ValueError as e:
            sys.exit(f"Couldn't parse {env}_EXTRA_ARGS: {e}")
        kinds[kind] = {
            "source": arr.ArrClient(kind, os.environ[f"{env}_URL"], os.environ[f"{env}_API_KEY"]),
            # The app abridgerr runs itself (see services.py), with abridgerr's API key.
            "abridged": arr.ArrClient(kind, services.app_url(kind), api_key),
            "root_folder": Path(os.environ[f"{env}_ROOT_FOLDER"]),
            # That app's own logs folder -- see arrlog.py.
            "logs_folder": Path(services.APPS[kind]["data"]) / "logs",
            "extra_args": extra_args,
        }
    if not kinds:
        sys.exit("Neither RADARR_URL nor SONARR_URL is set -- nothing to do.")

    return {
        "config_dir": config_dir,
        "api_key": api_key,
        # Where abridgerr's apps reach its mock indexer/download client/list.
        "abridgerr_url": f"http://127.0.0.1:{services.API_PORT}",
        "downloads": Path(downloads),
        "min_free_gb": min_free_gb,
        "encoder": encoder,
        "video_codec": video_codec,
        "kinds": kinds,
    }


CONFIG = None
JOBS = None
app = FastAPI()


def _kind(kind):
    if kind not in CONFIG["kinds"]:
        raise HTTPException(404, f"{kind} is not configured")
    return CONFIG["kinds"][kind]


def _check_key(apikey):
    if apikey != CONFIG["api_key"]:
        raise HTTPException(401, "bad apikey")


# --- releases ----------------------------------------------------------------

def radarr_releases(movie):
    """The releases we offer for a source movie with a file -- one per speed
    (see arr.SPEEDS), each only accepted by its own quality profile."""
    movie_file = movie.get("movieFile")
    if not movie.get("hasFile") or not movie_file:
        return []
    # The source file's own name (its release name, as downloaded), so the
    # abridged copy keeps it too: Radarr parses quality, edition, PROPER etc.
    # from it exactly as it did for the source.
    base = PurePosixPath(movie_file["relativePath"]).stem
    return [{
        "title": arr.release_title(base, movie_file.get("releaseGroup"), speed),
        "token": {"kind": "radarr", "tmdbId": movie["tmdbId"], "fileId": movie_file["id"], "speed": speed},
        # The abridged output ends up well under the source's size; Radarr
        # only uses this against quality-size limits.
        "size": int(movie_file.get("size", 0) * 0.5),
        "pub": movie_file.get("dateAdded"),
        "attrs": {"tmdbid": movie["tmdbId"], "imdb": (movie.get("imdbId") or "").removeprefix("tt")},
        "category": 2000,
    } for speed in arr.SPEEDS]


def sonarr_releases(series, episode_files, file_episodes):
    """The releases we offer for a source series' episode files -- like
    radarr_releases, one per speed per file, named after the file. A file
    covering several episodes (S01E01E02) is one release for all of them, as
    its name says. file_episodes: episode file id -> its (season, episode)s."""
    out = []
    for f in episode_files:
        eps = file_episodes.get(f["id"]) or [(f.get("seasonNumber"), None)]
        base = PurePosixPath(f["path"]).stem
        for speed in arr.SPEEDS:
            out.append({
                "title": arr.release_title(base, f.get("releaseGroup"), speed),
                "token": {"kind": "sonarr", "tvdbId": series["tvdbId"], "fileId": f["id"], "speed": speed},
                "size": int(f.get("size", 0) * 0.5),
                "pub": f.get("dateAdded"),
                "attrs": {"tvdbid": series["tvdbId"], "season": eps[0][0], "episode": eps[0][1],
                          "imdb": (series.get("imdbId") or "").removeprefix("tt")},
                "category": 5000,
            })
    return out


def _encode_token(token):
    return base64.urlsafe_b64encode(json.dumps(token, separators=(",", ":")).encode()).decode().rstrip("=")


def _decode_token(raw):
    return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


def _rss(kind, releases, offset=0, total=None):
    base = CONFIG["abridgerr_url"].rstrip("/")
    items = []
    for r in releases:
        link = escape(f"{base}/newznab/{kind}/nzb?id={_encode_token(r['token'])}&apikey={CONFIG['api_key']}")
        guid = escape(f"abridgerr-{kind}-{r['token']['fileId']}-{r['token'].get('speed', '')}")
        pub = r["pub"]
        try:
            ts = time.mktime(time.strptime(pub[:19], "%Y-%m-%dT%H:%M:%S")) if pub else time.time()
        except ValueError:
            ts = time.time()
        attrs = "".join(f'<newznab:attr name="{k}" value="{escape(str(v))}"/>'
                        for k, v in r["attrs"].items() if v not in ("", None))
        items.append(
            f"<item><title>{escape(r['title'])}</title>"
            f'<guid isPermaLink="false">{guid}</guid>'
            f"<link>{link}</link>"
            f"<pubDate>{formatdate(ts, usegmt=True)}</pubDate>"
            f'<enclosure url="{link}" length="{r["size"]}" type="application/x-nzb"/>'
            f'<newznab:attr name="category" value="{r["category"]}"/>'
            f'<newznab:attr name="size" value="{r["size"]}"/>'
            f"{attrs}</item>")
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">'
            f'<channel><title>abridgerr</title><newznab:response offset="{offset}" '
            f'total="{len(items) if total is None else total}"/>'
            f"{''.join(items)}</channel></rss>")


def _caps():
    return ('<?xml version="1.0" encoding="UTF-8"?><caps>'
            '<server version="1.0" title="abridgerr"/><limits max="100" default="100"/>'
            '<searching><search available="yes" supportedParams="q"/>'
            '<tv-search available="yes" supportedParams="q,season,ep,tvdbid"/>'
            '<movie-search available="yes" supportedParams="q,imdbid,tmdbid"/></searching>'
            '<categories><category id="2000" name="Movies"/><category id="5000" name="TV"/></categories>'
            "</caps>")


def _search_radarr(params):
    k = _kind("radarr")
    source = k["source"]
    tmdb_id = params.get("tmdbid")
    imdb_id = params.get("imdbid")
    if tmdb_id:
        movies = [source.movie_by_tmdb(int(tmdb_id))]
    elif imdb_id:
        imdb_id = imdb_id if imdb_id.startswith("tt") else f"tt{imdb_id}"
        movies = [m for m in source.movies() if m.get("imdbId") == imdb_id]
    elif params.get("q"):
        return []  # free-text search isn't supported -- Radarr always has the ids
    else:
        # RSS: every movie the abridged instance has that the source can
        # provide -- Radarr itself decides which are actually wanted.
        wanted = {m["tmdbId"] for m in k["abridged"].movies() if m.get("monitored")}
        movies = [m for m in source.movies() if m["tmdbId"] in wanted]
    releases = [r for m in movies if m for r in radarr_releases(m)]
    if not releases and not (tmdb_id or imdb_id):
        releases = [_placeholder_release(2000)]
    return releases


def _search_sonarr(params):
    """t=tvsearch by tvdbid, optionally narrowed to a season and episode; or
    RSS (no id): every monitored series of the abridged instance that the
    source can provide -- Sonarr itself decides which episodes are wanted."""
    k = _kind("sonarr")
    source = k["source"]
    tvdb_id = params.get("tvdbid")
    if tvdb_id:
        series = source.series_by_tvdb(int(tvdb_id))
        series = [series] if series else []
    elif params.get("q"):
        return []  # free-text search isn't supported -- Sonarr always has the ids
    else:
        wanted = {x["tvdbId"] for x in k["abridged"].series() if x.get("monitored")}
        series = [x for x in source.series() if x["tvdbId"] in wanted]
    season = params.get("season")
    episode = params.get("ep")
    releases = []
    for x in series:
        if not (x.get("statistics") or {}).get("episodeFileCount", 1):
            continue
        files = source.episode_files(x["id"])
        file_episodes = {}
        for e in source.episodes(x["id"]):
            if e.get("episodeFileId"):
                file_episodes.setdefault(e["episodeFileId"], []).append((e["seasonNumber"], e["episodeNumber"]))
        for eps in file_episodes.values():
            eps.sort()
        if season and season.isdigit():
            files = [f for f in files if f.get("seasonNumber") == int(season)]
        if episode and episode.isdigit():
            files = [f for f in files if any(ep == int(episode) for _, ep in file_episodes.get(f["id"], []))]
        releases += sonarr_releases(x, files, file_episodes)
    if not releases and not tvdb_id:
        releases = [_placeholder_release(5000)]
    return releases


def _placeholder_release(category):
    """Radarr/Sonarr's indexer test (not skippable, even with forceSave)
    fails on an empty RSS feed, which ours is until something's been
    requested. This keeps it non-empty without offering anything real: the
    title parses to no movie/series, so it's never grabbed."""
    return {"title": "abridgerr feed placeholder", "token": {"fileId": "placeholder"}, "size": 1,
            "pub": None, "attrs": {}, "category": category}


@app.get("/newznab/{kind}/api")
def newznab_api(kind: str, request: Request):
    params = dict(request.query_params)
    _kind(kind)
    t = params.get("t", "search")
    if t == "caps":
        return Response(_caps(), media_type="application/xml")
    _check_key(params.get("apikey"))
    try:
        releases = _search_radarr(params) if kind == "radarr" else _search_sonarr(params)
    except Exception as e:
        log(f"[!] {kind} search failed: {e}")
        raise HTTPException(502, str(e))
    # Newest first, paged like any Newznab indexer (a long-running show can
    # have hundreds of episode files, three releases each).
    releases.sort(key=lambda r: r["pub"] or "", reverse=True)
    offset = int(params.get("offset", 0) or 0)
    limit = min(int(params.get("limit", 100) or 100), 100)
    return Response(_rss(kind, releases[offset:offset + limit], offset, len(releases)),
                    media_type="application/rss+xml")


@app.get("/newznab/{kind}/nzb")
def newznab_nzb(kind: str, id: str, apikey: str = ""):
    _kind(kind)
    _check_key(apikey)
    token = _decode_token(id)
    # A stub NZB: Radarr/Sonarr only validate that it's an <nzb> with at
    # least one <file>; the job itself travels in <meta type="abridgerr">.
    nzb = (f'<?xml version="1.0" encoding="UTF-8"?><nzb xmlns="{NZB_NS}">'
           f'<head><meta type="abridgerr">{escape(json.dumps(token))}</meta></head>'
           '<file poster="abridgerr" date="0" subject="abridgerr"><groups><group>abridgerr</group></groups>'
           '<segments><segment bytes="1" number="1">abridgerr@abridgerr</segment></segments></file></nzb>')
    return Response(nzb, media_type="application/x-nzb",
                    headers={"Content-Disposition": 'attachment; filename="abridgerr.nzb"'})


# --- import list ---------------------------------------------------------------

def _listed_movies(source):
    return [m for m in source.movies() if m.get("hasFile")]


def _listed_series(source):
    return [x for x in source.series() if (x.get("statistics") or {}).get("episodeFileCount", 0) > 0]


# A mock Radarr/Sonarr API, just enough for the abridged instance's "Radarr"
# or "Sonarr" import list type (normally used to sync from another instance):
# it lists the titles to add, and the app syncs it natively (Radarr every 15
# minutes, Sonarr every 5). Only source titles with a file are served.
_LIST_EMPTY_RESOURCES = {"qualityprofile", "languageprofile", "tag", "rootfolder"}  # the list's filter dropdowns


@app.get("/list/{kind}/api/v3/{resource:path}")
def mock_arr_api(kind: str, resource: str, request: Request):
    k = _kind(kind)
    _check_key(request.headers.get("X-Api-Key") or request.query_params.get("apikey"))
    if resource == "movie" and kind == "radarr":
        return _listed_movies(k["source"])
    if resource == "series" and kind == "sonarr":
        return _listed_series(k["source"])
    if resource in _LIST_EMPTY_RESOURCES:
        return []
    log(f"Unhandled mock {kind} API call from its import list: GET /api/v3/{resource}")
    raise HTTPException(404, f"not mocked: {resource}")


# --- SABnzbd API -------------------------------------------------------------

def _token_from_nzb(data):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(data)
    meta = root.find(f"{{{NZB_NS}}}head/{{{NZB_NS}}}meta[@type='abridgerr']")
    if meta is None:
        raise HTTPException(400, "not an abridgerr NZB")
    return json.loads(meta.text)


def _job_meta_radarr(token):
    k = _kind("radarr")
    movie = k["source"].movie_by_tmdb(token["tmdbId"])
    if not movie or not movie.get("hasFile"):
        raise RuntimeError(f"source Radarr no longer has a file for tmdbId {token['tmdbId']}")
    lang = None
    abridged = k["abridged"].movie_by_tmdb(token["tmdbId"])
    if abridged:
        lang = arr.lang_override(k["abridged"].tag_labels(abridged))
    lang = lang or arr.original_language_alpha3(movie)
    if not lang:
        raise RuntimeError(f"no language for {movie['title']!r}: no original language on the source "
                           f"and no abridgerr-lang-<code> tag on the abridged instance")
    return {
        "source_path": movie["movieFile"]["path"],
        "speed": token["speed"],
        "lang": lang,
        "size_bytes": movie["movieFile"].get("size", 0),
        "extra_args": k["extra_args"],
    }


def _job_meta_sonarr(token):
    k = _kind("sonarr")
    try:
        f = k["source"].request(f"/episodefile/{token['fileId']}")
    except RuntimeError:
        raise RuntimeError(f"source Sonarr no longer has episode file {token['fileId']}") from None
    series = k["source"].series_by_tvdb(token["tvdbId"]) or {}
    lang = None
    abridged = k["abridged"].series_by_tvdb(token["tvdbId"])
    if abridged:
        lang = arr.lang_override(k["abridged"].tag_labels(abridged))
    lang = lang or arr.original_language_alpha3(series)
    if not lang:
        raise RuntimeError(f"no language for {series.get('title', token['tvdbId'])!r}: no original language "
                           f"on the source and no abridgerr-lang-<code> tag on the abridged instance")
    return {
        "source_path": f["path"],
        "speed": token["speed"],
        "lang": lang,
        "size_bytes": f.get("size", 0),
        "extra_args": k["extra_args"],
    }


def _fmt_timeleft(seconds):
    if seconds is None:
        return "0:00:00"
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def _queue_slot(index, job):
    mb = job["size_bytes"] / 1024 ** 2
    return {
        "status": job["status"],
        "index": index,
        "timeleft": _fmt_timeleft(job["eta_seconds"] if job["status"] == "Downloading" else None),
        "mb": f"{mb:.2f}",
        "mbleft": f"{mb * (100 - job['percentage']) / 100:.2f}",
        "percentage": str(int(job["percentage"])),
        "filename": job["name"],
        "priority": "Normal",
        "cat": job["category"],
        "nzo_id": job["nzo_id"],
    }


def _history_slot(job):
    return {
        "nzo_id": job["nzo_id"],
        "name": job["name"],
        "nzb_name": f"{job['name']}.nzb",
        "category": job["category"],
        "bytes": job["size_bytes"],
        "download_time": int((job["finished"] or 0) - (job["started"] or 0)),
        "storage": job["storage"],
        "status": job["status"],
        "fail_message": job["fail_message"],
    }


@app.api_route("/sab/{kind}/api", methods=["GET", "POST"])
async def sab_api(kind: str, request: Request):
    params = dict(request.query_params)
    form = None
    if request.method == "POST":
        form = await request.form()
        params.update({k: v for k, v in form.items() if isinstance(v, str)})
    _kind(kind)
    mode = params.get("mode")
    if mode == "version":
        return {"version": SAB_VERSION}
    _check_key(params.get("apikey"))
    category_dir = str(CONFIG["downloads"] / arr.CATEGORY)

    if mode == "get_config":
        return {"config": {
            "misc": {"complete_dir": str(CONFIG["downloads"]), "download_dir": str(CONFIG["downloads"]),
                     "pre_check": False, "enable_tv_sorting": False, "enable_movie_sorting": False,
                     "enable_date_sorting": False, "history_retention": "", "history_retention_option": "all",
                     "history_retention_number": 0},
            "categories": [{"name": "*", "order": 0, "pp": "3", "script": "None", "dir": "", "priority": 0},
                           {"name": arr.CATEGORY, "order": 1, "pp": "", "script": "Default",
                            "dir": category_dir, "priority": -100}],
            "sorters": [],
        }}
    if mode == "fullstatus":
        return {"status": {"completedir": str(CONFIG["downloads"])}}

    if mode in ("addfile", "addurl"):
        name = params.get("nzbname")
        try:
            if mode == "addfile":
                upload = form.get("name") if form else None
                if upload is None or isinstance(upload, str):
                    raise HTTPException(400, "missing NZB upload")
                token = _token_from_nzb(await upload.read())
                # Radarr/Sonarr send the release title as the upload's
                # filename rather than as nzbname -- and it's what their
                # import parses the finished folder/file name against.
                name = name or upload.filename
            else:
                from urllib.parse import parse_qs, urlparse
                token = _decode_token(parse_qs(urlparse(params["name"]).query)["id"][0])
            meta = _job_meta_radarr(token) if kind == "radarr" else _job_meta_sonarr(token)
        except HTTPException:
            raise
        except Exception as e:
            log(f"[!] Couldn't add job: {e}")
            return {"status": False, "error": str(e)}
        name = (name or f"abridgerr-{token['fileId']}").removesuffix(".nzb")
        nzo_id = JOBS.add(kind, params.get("cat") or arr.CATEGORY, name, meta)
        return {"status": True, "nzo_ids": [nzo_id]}

    if mode == "queue":
        if params.get("name") == "delete":
            for nzo_id in params.get("value", "").split(","):
                JOBS.delete(nzo_id, params.get("del_files") == "1")
            return {"status": True}
        jobs = JOBS.list(kind, {"Queued", "Downloading"})
        jobs.sort(key=lambda j: (j["status"] != "Downloading", j["added"]))
        return {"queue": {"paused": False, "slots": [_queue_slot(i, j) for i, j in enumerate(jobs)]}}

    if mode == "history":
        if params.get("name") == "delete":
            for nzo_id in params.get("value", "").split(","):
                JOBS.delete(nzo_id, params.get("del_files") == "1")
            return {"status": True}
        jobs = JOBS.list(kind, {"Completed", "Failed"})
        jobs.sort(key=lambda j: j["finished"] or 0, reverse=True)
        return {"history": {"slots": [_history_slot(j) for j in jobs]}}

    if mode == "retry":
        ok = JOBS.retry(params.get("value", ""))
        return {"status": ok, "nzo_id": params.get("value", "")}

    if mode == "pause" or mode == "resume":
        return {"status": True}

    log(f"Unhandled SABnzbd mode {mode!r} from {kind}: {params}")
    return JSONResponse({"status": False, "error": f"unsupported mode {mode}"}, status_code=400)


def main():
    global CONFIG, JOBS
    CONFIG = load_config()
    CONFIG["downloads"].mkdir(parents=True, exist_ok=True)
    (CONFIG["downloads"] / arr.CATEGORY).mkdir(exist_ok=True)
    for kind, k in CONFIG["kinds"].items():
        k["log"] = ArrLog(k["logs_folder"], k["abridged"])
    JOBS = JobStore(CONFIG["config_dir"] / "jobs.json", CONFIG["downloads"],
                    {kind: k["log"] for kind, k in CONFIG["kinds"].items()}, CONFIG["min_free_gb"],
                    CONFIG["encoder"], CONFIG["video_codec"])

    for kind, k in CONFIG["kinds"].items():
        k["root_folder"].mkdir(parents=True, exist_ok=True)
        log(f"{kind}: source {k['source'].url} -> abridged {k['abridged'].url} "
            f"(root folder {k['root_folder']}, logs to {k['logs_folder']})")
        arr.provision_forever(k["abridged"], k["source"], CONFIG["abridgerr_url"], CONFIG["api_key"], k["root_folder"])

    threading.Thread(target=JOBS.run_forever, daemon=True).start()
    children = services.start_all(CONFIG["api_key"], list(CONFIG["kinds"]))
    for kind in CONFIG["kinds"]:
        app_ = services.APPS[kind]
        log(f"{app_['name']}: http://<this host>:{services.PUBLIC_PORT}{app_['base']}/")
    # Internal only: just abridgerr's own Radarr talks to these. Run in a
    # thread so uvicorn leaves signals alone (it only installs its handlers
    # on the main thread): on SIGTERM/SIGINT the main thread stops Radarr
    # gracefully first, then nginx, then the API -- see services.Service.stop.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=services.API_PORT, log_level="warning"))
    api = threading.Thread(target=server.run, daemon=True)
    api.start()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    log("Shutting down...")
    services.stop_all(children)
    server.should_exit = True
    api.join(5)
    log("Stopped.")


if __name__ == "__main__":
    main()
