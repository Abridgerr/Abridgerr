#!/usr/bin/env python3
"""
server.py -- Native abridgerr web server: REST API, real-time SSE event stream,
artwork proxy for source Radarr/Sonarr, and static SPA hosting on ABRIDGERR_PORT.
"""
import asyncio
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import sys
import threading
import time
import urllib.request

import anyio
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from abridge_core.activity import ACTIVITY_VERSION
from abridge_core.analyze import analyze_media
from abridge_core.studio import extract_studio_card
from abridge_core.subtitles import canonical_lang
import arr
from db import ENCODE_SPEEDS, VALID_SPEEDS, Database
from movielens import MovieLensAuthError, MovieLensClient, MovieLensSyncer, parse_session_cookie
from ratings import RottenTomatoesClient, RottenTomatoesSyncer
from rules import sanitize_rules
from sync import LibrarySyncer
from worker import EncodeWorker, EventBroadcaster

ENCODER_CHOICES = {"auto", "qsv", "vaapi", "nvenc", "cpu"}
VIDEO_CODEC_CHOICES = {"h264", "hevc"}
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
ASSETS_DIR = APP_DIR / "assets"


def log(msg):
    print(f"[server] {msg}", flush=True)


def load_config():
    config_dir = Path(os.environ.get("ABRIDGERR_CONFIG_DIR", "/config"))
    port = int(os.environ.get("ABRIDGERR_PORT", 5656))

    encoder = os.environ.get("ENCODER", "auto")
    video_codec = os.environ.get("VIDEO_CODEC", "hevc")
    if encoder not in ENCODER_CHOICES:
        sys.exit(f"ENCODER={encoder!r} is not one of {sorted(ENCODER_CHOICES)}.")
    if video_codec not in VIDEO_CODEC_CHOICES:
        sys.exit(f"VIDEO_CODEC={video_codec!r} is not one of {sorted(VIDEO_CODEC_CHOICES)}.")
    try:
        video_quality = int(os.environ.get("VIDEO_QUALITY") or 20)
    except ValueError:
        sys.exit(f"VIDEO_QUALITY={os.environ['VIDEO_QUALITY']!r} isn't an integer.")
    video_quality = max(1, min(51, video_quality))

    scratch = os.environ.get("SCRATCH_FOLDER") or os.environ.get("DOWNLOADS_FOLDER") or "/scratch"
    try:
        min_free_gb = float(os.environ.get("MIN_FREE_GB") or 0)
    except ValueError:
        sys.exit(f"MIN_FREE_GB={os.environ['MIN_FREE_GB']!r} isn't a number.")

    sources = {}
    root_folders = {}
    extra_args = {}
    for kind, env, out_env, extra_env in (
        ("radarr", "RADARR", "MOVIES_OUTPUT_DIR", "MOVIES_EXTRA_ARGS"),
        ("sonarr", "SONARR", "SHOWS_OUTPUT_DIR", "SHOWS_EXTRA_ARGS"),
    ):
        if not os.environ.get(f"{env}_URL"):
            continue
        out_dir = os.environ.get(out_env) or os.environ.get(f"{env}_ROOT_FOLDER")
        missing = []
        if not os.environ.get(f"{env}_API_KEY"):
            missing.append(f"{env}_API_KEY")
        if not out_dir:
            missing.append(out_env)
        if missing:
            sys.exit(f"{env}_URL is set, so {' and '.join(missing)} must be set too.")
        raw_extra = os.environ.get(extra_env) or os.environ.get(f"{env}_EXTRA_ARGS", "")
        try:
            extra_args[kind] = shlex.split(raw_extra)
        except ValueError as e:
            sys.exit(f"Couldn't parse {extra_env}: {e}")
        sources[kind] = arr.ArrClient(kind, os.environ[f"{env}_URL"], os.environ[f"{env}_API_KEY"])
        root_folders[kind] = Path(out_dir)

    if not sources:
        sys.exit("Neither RADARR_URL nor SONARR_URL is set -- nothing to do.")

    movielens_cookies_file = Path(
        os.environ.get("MOVIELENS_COOKIES_FILE") or str(config_dir / "movielens_cookies.txt")
    )
    os.environ.setdefault("ABRIDGERR_OCR_CACHE_DIR", str(config_dir / "ocr_cache"))

    return {
        "config_dir": config_dir,
        "port": port,
        "scratch": Path(scratch),
        "movielens_cookies_file": movielens_cookies_file,
        "sources": sources,
        "root_folders": root_folders,
        "extra_args": extra_args,
        "env_defaults": {
            "encoder": encoder,
            "video_codec": video_codec,
            "video_quality": video_quality,
            "min_free_gb": min_free_gb,
            "plex_url": os.environ.get("PLEX_URL", ""),
            "plex_token": os.environ.get("PLEX_TOKEN", ""),
            "jellyfin_url": os.environ.get("JELLYFIN_URL", ""),
            "jellyfin_api_key": os.environ.get("JELLYFIN_API_KEY", ""),
        },
    }


CONFIG = None
DB = None
BROADCASTER = None
WORKER = None
SYNCER = None
MOVIELENS_CLIENT = None
MOVIELENS_SYNCER = None
RT_CLIENT = None
RT_SYNCER = None

app = FastAPI(title="Abridgerr")


def _disk_info(path):
    try:
        u = shutil.disk_usage(path)
        return {
            "path": str(path),
            "total_bytes": u.total,
            "used_bytes": u.used,
            "free_bytes": u.free,
            "free_gb": round(u.free / (1024 ** 3), 1),
            "used_pct": round(u.used / u.total * 100.0, 1) if u.total else 0.0,
        }
    except OSError:
        return {"path": str(path), "total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "free_gb": 0.0, "used_pct": 0.0}


def _analyze_cached(path, lang=None, sub_track=None, audio_track=None, cross_lang=True):
    p = Path(path)
    if not p.is_file():
        raise HTTPException(404, f"Source file not found on disk: {path}")
    st = p.stat()
    # Only reuse cache when default track selection is requested
    use_cache = sub_track is None and audio_track is None
    if use_cache:
        cached = DB.get_probe_cache(path, st.st_mtime, st.st_size)
        if cached is not None and (cached.get("activity") or {}).get("version") == ACTIVITY_VERSION:
            return cached
    result = analyze_media(
        path, lang=lang, sub_track=sub_track, audio_track=audio_track, cross_lang=cross_lang
    )
    if use_cache:
        DB.set_probe_cache(path, st.st_mtime, st.st_size, result)
    return result


# --- health & stats --------------------------------------------------------

@app.get("/api/health")
def api_health():
    return {"status": "ok"}


@app.get("/api/stats")
def api_stats():
    stats = DB.get_stats()
    settings = DB.get_settings()
    stats.update({
        "radarr_enabled": "radarr" in CONFIG["sources"],
        "sonarr_enabled": "sonarr" in CONFIG["sources"],
        "syncing": SYNCER.syncing,
        "last_sync_at": SYNCER.last_sync_at,
        "last_sync_error": SYNCER.last_sync_error,
        "encoder": settings.get("encoder", "auto"),
        "video_codec": settings.get("video_codec", "h264"),
        "min_free_gb": settings.get("min_free_gb", 0),
        "disk": _disk_info(CONFIG["scratch"]),
    })
    return stats


# --- movies ----------------------------------------------------------------

@app.get("/api/movies")
def api_list_movies(search: str = "", status: str = "all", speed: str = "all", sort: str = "added_desc"):
    return {"movies": DB.list_movies(search=search, status=status, speed=speed, sort=sort)}


@app.get("/api/movies/{tmdb_id}")
def api_get_movie(tmdb_id: int):
    movie = DB.get_movie(tmdb_id)
    if not movie:
        raise HTTPException(404, "Movie not found")
    if movie.get("studio_card_ts") is not None and not _studio_card_path(tmdb_id).is_file():
        movie["studio_card_ts"] = None
    probe = None
    if movie.get("source_path") and Path(movie["source_path"]).is_file():
        st = Path(movie["source_path"]).stat()
        probe = DB.get_probe_cache(movie["source_path"], st.st_mtime, st.st_size)
    return {
        "movie": movie,
        "jobs": DB.list_media_jobs("movie", tmdb_id),
        "probe": probe,
        "cached_speeds": SYNCER.get_cached_movie_speeds(tmdb_id),
    }


@app.patch("/api/movies/{tmdb_id}")
async def api_update_movie(tmdb_id: int, request: Request):
    body = await request.json()
    movie = DB.get_movie(tmdb_id)
    if not movie:
        raise HTTPException(404, "Movie not found")

    updates = {}
    requeue = False
    if "speed" in body:
        sp = str(body["speed"]).lower()
        if sp not in VALID_SPEEDS:
            raise HTTPException(400, f"Invalid speed {sp!r}")
        updates["speed"] = sp
        updates["speed_manual"] = True
        if sp != movie["speed"]:
            requeue = True
    if "lang_override" in body:
        val = (body["lang_override"] or "").strip()
        updates["lang_override"] = canonical_lang(val) if val else None
        if updates["lang_override"] != movie.get("lang_override"):
            requeue = True
    for key in ("audio_track", "sub_track", "embed_subs", "burn_subs", "extra_args"):
        if key in body:
            updates[key] = body[key]
            if body[key] != movie.get(key):
                requeue = True

    updated = await anyio.to_thread.run_sync(lambda: DB.update_movie(tmdb_id, **updates))
    swapped = False
    if updated["speed"] == "off":
        await anyio.to_thread.run_sync(SYNCER.remove_movie_output, tmdb_id)
        updated = DB.get_movie(tmdb_id)
    elif updated["speed"] == "original":
        await anyio.to_thread.run_sync(SYNCER.link_original_movie, tmdb_id)
        updated = DB.get_movie(tmdb_id)
        swapped = updated["status"] == "completed" and updated["output_speed"] == "original"
    elif requeue and updated["speed"] in ENCODE_SPEEDS:
        force = any(k in body for k in ("lang_override", "audio_track", "sub_track", "embed_subs", "burn_subs", "extra_args"))
        job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_movie(tmdb_id, force=force, purge_cache=force))
        updated = DB.get_movie(tmdb_id)
        swapped = job is None and updated["status"] == "completed" and updated["output_speed"] == updated["speed"]

    BROADCASTER.publish("library_updated", {"tmdb_id": tmdb_id})
    return {
        "movie": updated,
        "swapped": swapped,
        "cached_speeds": SYNCER.get_cached_movie_speeds(tmdb_id),
    }


@app.delete("/api/movies/{tmdb_id}")
async def api_delete_movie(tmdb_id: int):
    movie = DB.get_movie(tmdb_id)
    if not movie:
        raise HTTPException(404, "Movie not found")
    try:
        res = await anyio.to_thread.run_sync(lambda: SYNCER.delete_movie_in_radarr(tmdb_id))
    except Exception as e:
        raise HTTPException(502, f"Failed to delete movie in Radarr: {e}")
    return res


@app.post("/api/movies/bulk")
async def api_bulk_movies(request: Request):
    body = await request.json()
    tmdb_ids = [int(i) for i in body.get("tmdb_ids", [])]
    sp = str(body.get("speed", "")).lower()
    if sp not in VALID_SPEEDS:
        raise HTTPException(400, f"Invalid speed {sp!r}")

    def _apply():
        for tid in tmdb_ids:
            m = DB.get_movie(tid)
            if not m:
                continue
            DB.update_movie(tid, speed=sp, speed_manual=True)
            if sp == "off":
                SYNCER.remove_movie_output(tid)
            elif sp == "original":
                SYNCER.link_original_movie(tid)
            else:
                SYNCER.queue_movie(tid)

    await anyio.to_thread.run_sync(_apply)
    BROADCASTER.publish("library_updated", {})
    BROADCASTER.publish("jobs_updated", {})
    return {"updated": len(tmdb_ids)}


@app.post("/api/movies/{tmdb_id}/reabridge")
async def api_reabridge_movie(tmdb_id: int):
    movie = DB.get_movie(tmdb_id)
    if not movie:
        raise HTTPException(404, "Movie not found")
    if movie["speed"] not in ENCODE_SPEEDS:
        default_sp = DB.get_settings().get("default_movie_speed", "heavy")
        if default_sp not in ENCODE_SPEEDS:
            default_sp = "heavy"
        DB.update_movie(tmdb_id, speed=default_sp)
    job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_movie(tmdb_id, force=True, purge_cache=True))
    BROADCASTER.publish("library_updated", {"tmdb_id": tmdb_id})
    return {
        "movie": DB.get_movie(tmdb_id),
        "job": job,
        "cached_speeds": SYNCER.get_cached_movie_speeds(tmdb_id),
    }


@app.post("/api/movies/analyze-missing")
async def api_analyze_missing_movies(request: Request):
    force = False
    try:
        body = await request.json()
        force = bool(body.get("force"))
    except Exception:
        pass
    count = await anyio.to_thread.run_sync(lambda: SYNCER.queue_missing_movie_analyses(force=force))
    return {"queued": count}


@app.post("/api/movies/{tmdb_id}/analyze")
async def api_analyze_movie(tmdb_id: int):
    movie = DB.get_movie(tmdb_id)
    if not movie:
        raise HTTPException(404, "Movie not found")
    if not movie.get("source_path") or not Path(movie["source_path"]).is_file():
        raise HTTPException(404, "Source file not found on disk")
    job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_analyze_movie(tmdb_id))
    return {"status": "queued", "movie": movie, "job": job}


def _studio_card_path(tmdb_id):
    return CONFIG["config_dir"] / "studio_cards" / f"{int(tmdb_id)}.jpg"


@app.get("/api/movies/{tmdb_id}/studio-card")
def api_get_studio_card(tmdb_id: int):
    card_path = _studio_card_path(tmdb_id)
    if not card_path.is_file():
        raise HTTPException(404, "Studio card not captured yet")
    return FileResponse(
        str(card_path),
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.post("/api/movies/{tmdb_id}/studio-card")
async def api_capture_studio_card(tmdb_id: int):
    movie = DB.get_movie(tmdb_id)
    if not movie:
        raise HTTPException(404, "Movie not found")
    src = movie.get("source_path")
    if not src or not Path(src).is_file():
        raise HTTPException(404, "Source file not found on disk")

    card_path = _studio_card_path(tmdb_id)
    ts = await anyio.to_thread.run_sync(
        lambda: extract_studio_card(src, str(card_path))
    )
    if ts is None:
        raise HTTPException(500, "Failed to capture studio card frame")
    updated = DB.update_movie(tmdb_id, studio_card_ts=ts)
    BROADCASTER.publish("library_updated", {"tmdb_id": tmdb_id})
    return {"movie": updated, "studio_card_ts": ts}


@app.post("/api/movies/{tmdb_id}/movielens")
async def api_refresh_movie_movielens(tmdb_id: int):
    movie = DB.get_movie(tmdb_id)
    if not movie:
        raise HTTPException(404, "Movie not found")
    errors = []
    if RT_SYNCER is not None:
        try:
            movie = await anyio.to_thread.run_sync(lambda: RT_SYNCER.sync_movie(tmdb_id))
        except Exception as e:
            errors.append(f"Rotten Tomatoes: {e}")
    if MOVIELENS_CLIENT.is_configured():
        try:
            movie = await anyio.to_thread.run_sync(lambda: MOVIELENS_SYNCER.sync_movie(tmdb_id))
        except MovieLensAuthError as e:
            raise HTTPException(401, str(e))
        except Exception as e:
            errors.append(f"MovieLens: {e}")
    return {"movie": movie, "errors": errors}


@app.post("/api/series/{tvdb_id}/ratings")
async def api_refresh_series_ratings(tvdb_id: int):
    series = DB.get_series_detail(tvdb_id)
    if not series:
        raise HTTPException(404, "Series not found")
    try:
        updated = await anyio.to_thread.run_sync(lambda: RT_SYNCER.sync_series(tvdb_id))
    except Exception as e:
        raise HTTPException(502, str(e))
    return {"series": updated}


# --- TV series, seasons & episodes -----------------------------------------

@app.get("/api/series")
def api_list_series(search: str = "", status: str = "all", speed: str = "all", sort: str = "title"):
    return {"series": DB.list_series(search=search, status=status, speed=speed, sort=sort)}


@app.get("/api/series/{tvdb_id}")
def api_get_series(tvdb_id: int):
    detail = DB.get_series_detail(tvdb_id)
    if not detail:
        raise HTTPException(404, "Series not found")
    return {"series": detail}


@app.patch("/api/series/{tvdb_id}")
async def api_update_series(tvdb_id: int, request: Request):
    body = await request.json()
    series = DB.get_series_detail(tvdb_id)
    if not series:
        raise HTTPException(404, "Series not found")

    updates = {}
    if "speed" in body:
        sp = str(body["speed"]).lower()
        if sp not in VALID_SPEEDS:
            raise HTTPException(400, f"Invalid speed {sp!r}")
        updates["speed"] = sp
    if "auto_abridge" in body:
        updates["auto_abridge"] = bool(body["auto_abridge"])
    if "lang_override" in body:
        val = (body["lang_override"] or "").strip()
        updates["lang_override"] = canonical_lang(val) if val else None

    def _apply():
        updated = DB.update_series(tvdb_id, **updates)
        if "speed" in updates or "lang_override" in updates:
            force = "lang_override" in updates
            for sea in updated["seasons"]:
                for ep in sea["episodes"]:
                    eff = ep["effective_speed"]
                    if eff == "off":
                        SYNCER.remove_episode_output(ep["source_file_id"])
                    elif eff == "original":
                        SYNCER.link_original_episode(ep["source_file_id"])
                    elif updated["auto_abridge"] or "speed" in updates:
                        SYNCER.queue_episode(ep["source_file_id"], force=force)
        return DB.get_series_detail(tvdb_id)

    updated = await anyio.to_thread.run_sync(_apply)
    BROADCASTER.publish("library_updated", {"tvdb_id": tvdb_id})
    BROADCASTER.publish("jobs_updated", {})
    return {"series": updated}


@app.patch("/api/series/{tvdb_id}/seasons/{season_number}")
async def api_update_season(tvdb_id: int, season_number: int, request: Request):
    body = await request.json()
    sp = body.get("speed")
    if sp is not None and sp != "inherit":
        sp = str(sp).lower()
        if sp not in VALID_SPEEDS:
            raise HTTPException(400, f"Invalid speed {sp!r}")

    def _apply():
        DB.set_season_speed(tvdb_id, season_number, sp)
        detail = DB.get_series_detail(tvdb_id)
        if not detail:
            raise HTTPException(404, "Series not found")
        for sea in detail["seasons"]:
            if sea["season_number"] != season_number:
                continue
            for ep in sea["episodes"]:
                if ep["effective_speed"] == "off":
                    SYNCER.remove_episode_output(ep["source_file_id"])
                elif ep["effective_speed"] == "original":
                    SYNCER.link_original_episode(ep["source_file_id"])
                else:
                    SYNCER.queue_episode(ep["source_file_id"])
        return DB.get_series_detail(tvdb_id)

    updated = await anyio.to_thread.run_sync(_apply)
    BROADCASTER.publish("library_updated", {"tvdb_id": tvdb_id})
    BROADCASTER.publish("jobs_updated", {})
    return {"series": updated}


@app.patch("/api/episodes/{source_file_id}")
async def api_update_episode(source_file_id: int, request: Request):
    body = await request.json()
    ep = DB.get_episode_file(source_file_id)
    if not ep:
        raise HTTPException(404, "Episode file not found")

    updates = {}
    force = False
    if "speed" in body:
        sp = body["speed"]
        if sp is None or sp == "inherit":
            updates["speed_override"] = None
        else:
            sp = str(sp).lower()
            if sp not in VALID_SPEEDS:
                raise HTTPException(400, f"Invalid speed {sp!r}")
            updates["speed_override"] = sp
    if "lang_override" in body:
        val = (body["lang_override"] or "").strip()
        updates["lang_override"] = canonical_lang(val) if val else None
        force = True
    for key in ("audio_track", "sub_track"):
        if key in body:
            updates[key] = body[key]
            force = True

    def _apply():
        updated = DB.update_episode_file(source_file_id, **updates)
        if updated["effective_speed"] == "off":
            SYNCER.remove_episode_output(source_file_id)
        elif updated["effective_speed"] == "original":
            SYNCER.link_original_episode(source_file_id)
        else:
            SYNCER.queue_episode(source_file_id, force=force)
        return DB.get_episode_file(source_file_id)

    updated = await anyio.to_thread.run_sync(_apply)
    BROADCASTER.publish("library_updated", {"tvdb_id": ep["tvdb_id"]})
    BROADCASTER.publish("jobs_updated", {})
    return {"episode": updated}


@app.post("/api/episodes/{source_file_id}/reabridge")
async def api_reabridge_episode(source_file_id: int):
    ep = DB.get_episode_file(source_file_id)
    if not ep:
        raise HTTPException(404, "Episode file not found")
    if ep["effective_speed"] not in ENCODE_SPEEDS:
        DB.update_episode_file(source_file_id, speed_override="heavy")
    job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_episode(source_file_id, force=True, purge_cache=True))
    BROADCASTER.publish("library_updated", {"tvdb_id": ep["tvdb_id"]})
    return {"episode": DB.get_episode_file(source_file_id), "job": job}


@app.post("/api/episodes/{source_file_id}/analyze")
async def api_analyze_episode(source_file_id: int):
    ep = DB.get_episode_file(source_file_id)
    if not ep:
        raise HTTPException(404, "Episode file not found")
    if not ep.get("source_path") or not Path(ep["source_path"]).is_file():
        raise HTTPException(404, "Source file not found on disk")
    job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_analyze_episode(source_file_id))
    return {"status": "queued", "episode": ep, "job": job}


# --- jobs & activity -------------------------------------------------------

@app.get("/api/jobs")
def api_list_jobs(limit: int = 100):
    return DB.list_jobs(limit_history=max(1, min(limit, 500)))


@app.get("/api/jobs/{job_id}/logs")
def api_job_logs(job_id: int):
    return {"job_id": job_id, "lines": WORKER.get_live_logs(job_id)}


@app.post("/api/jobs/{job_id}/cancel")
async def api_cancel_job(job_id: int):
    ok = await anyio.to_thread.run_sync(WORKER.cancel_job, job_id)
    if not ok:
        raise HTTPException(404, "Job not cancellable")
    return {"status": "cancelled"}


@app.post("/api/jobs/{job_id}/prioritize")
def api_prioritize_job(job_id: int):
    job = DB.prioritize_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    BROADCASTER.publish("jobs_updated", {"job_id": job_id})
    return {"job": job}


@app.post("/api/jobs/{job_id}/retry")
async def api_retry_job(job_id: int):
    job = DB.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job.get("job_type") == "analyze":
        if job["media_type"] == "movie":
            new_job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_analyze_movie(int(job["media_key"])))
        else:
            new_job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_analyze_episode(int(job["media_key"])))
    elif job["media_type"] == "movie":
        new_job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_movie(int(job["media_key"]), force=True))
    else:
        new_job = await anyio.to_thread.run_sync(lambda: SYNCER.queue_episode(int(job["media_key"]), force=True))
    return {"job": new_job}


@app.delete("/api/jobs/{job_id}")
def api_delete_job(job_id: int):
    ok = DB.delete_job(job_id)
    BROADCASTER.publish("jobs_updated", {})
    return {"deleted": ok}


@app.post("/api/jobs/clear-history")
def api_clear_history():
    DB.clear_history()
    BROADCASTER.publish("jobs_updated", {})
    return {"status": "ok"}


# --- SSE live stream -------------------------------------------------------

@app.get("/api/events")
async def api_events(request: Request):
    loop = asyncio.get_running_loop()
    queue = BROADCASTER.subscribe(loop)

    async def event_gen():
        try:
            yield f"event: hello\ndata: {json.dumps({'ts': time.time()})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"event: {item['event']}\ndata: {json.dumps(item['data'])}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            BROADCASTER.unsubscribe(queue)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- artwork proxy ---------------------------------------------------------

@app.get("/api/artwork/{kind}/{source_id}/{cover_type}")
def api_artwork(kind: str, source_id: int, cover_type: str):
    if kind not in CONFIG["sources"] or cover_type not in ("poster", "fanart", "banner"):
        raise HTTPException(404, "Not found")
    client = CONFIG["sources"][kind]
    # Use the authenticated /api/v3/mediacover endpoint (works even when form
    # login redirects /MediaCover/* to /login), preferring compact thumbnails.
    if cover_type == "fanart":
        candidates = [
            f"/api/v3/mediacover/{source_id}/fanart-1280.jpg",
            f"/api/v3/mediacover/{source_id}/fanart.jpg",
            f"/MediaCover/{source_id}/fanart-1280.jpg",
            f"/MediaCover/{source_id}/fanart.jpg",
        ]
    else:
        candidates = [
            f"/api/v3/mediacover/{source_id}/{cover_type}-500.jpg",
            f"/api/v3/mediacover/{source_id}/{cover_type}.jpg",
            f"/MediaCover/{source_id}/{cover_type}-500.jpg",
            f"/MediaCover/{source_id}/{cover_type}.jpg",
        ]
    for path in candidates:
        try:
            status, ctype, raw = client.fetch_binary(path, timeout=8)
            if status == 200 and raw:
                return Response(
                    raw,
                    media_type=ctype,
                    headers={"Cache-Control": "public, max-age=86400"},
                )
        except Exception:
            continue
    raise HTTPException(404, "Artwork unavailable")


# --- settings, sync & webhooks ---------------------------------------------

@app.get("/api/settings")
def api_get_settings():
    settings = DB.get_settings()
    connections = {}
    for kind, client in CONFIG["sources"].items():
        try:
            st = client.system_status()
            connections[kind] = {
                "url": client.url,
                "root_folder": str(CONFIG["root_folders"][kind]),
                "connected": True,
                "version": (st or {}).get("version", ""),
            }
        except Exception as e:
            connections[kind] = {
                "url": client.url,
                "root_folder": str(CONFIG["root_folders"][kind]),
                "connected": False,
                "error": str(e),
            }
    ml_status = MOVIELENS_CLIENT.check_status() if MOVIELENS_CLIENT else {"configured": False, "connected": False}
    if MOVIELENS_SYNCER:
        ml_status["syncing"] = MOVIELENS_SYNCER.syncing
        ml_status["last_sync_at"] = MOVIELENS_SYNCER.last_sync_at
        if MOVIELENS_SYNCER.last_error and not ml_status.get("error"):
            ml_status["error"] = MOVIELENS_SYNCER.last_error
    return {
        "settings": settings,
        "connections": connections,
        "disk": _disk_info(CONFIG["scratch"]),
        "movielens": ml_status,
    }


@app.post("/api/movielens/sync")
async def api_movielens_sync(request: Request):
    force = False
    try:
        body = await request.json()
        force = bool(body.get("force"))
    except Exception:
        pass
    if not MOVIELENS_CLIENT.is_configured():
        raise HTTPException(400, f"No ml4_session cookie found in {CONFIG['movielens_cookies_file']}")
    started = MOVIELENS_SYNCER.trigger_async(force=force)
    return {"status": "started" if started else "already_running"}


@app.post("/api/movielens/cookies")
async def api_movielens_import_cookies(request: Request):
    body = await request.json()
    content = str(body.get("content") or "")
    session = parse_session_cookie(content)
    if not session:
        raise HTTPException(
            400,
            "No ml4_session cookie found. Export cookies from movielens.org (Netscape cookies.txt, JSON, or ml4_session=...).",
        )
    target = Path(CONFIG["movielens_cookies_file"])
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".{target.name}.tmp"
        tmp.write_text(content, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except OSError as e:
        raise HTTPException(500, f"Cannot write cookies file {target} (is it mounted read-only?): {e}")

    status = await anyio.to_thread.run_sync(lambda: MOVIELENS_CLIENT.check_status(force=True))
    if status.get("connected"):
        MOVIELENS_SYNCER.trigger_async(force=False)
    return {"movielens": status}


@app.patch("/api/settings")
async def api_update_settings(request: Request):
    body = await request.json()
    if "encoder" in body and body["encoder"] not in ENCODER_CHOICES:
        raise HTTPException(400, "Invalid encoder")
    if "video_codec" in body and body["video_codec"] not in VIDEO_CODEC_CHOICES:
        raise HTTPException(400, "Invalid video_codec")
    for k in ("default_movie_speed", "default_show_speed"):
        if k in body and body[k] not in VALID_SPEEDS:
            raise HTTPException(400, f"Invalid {k}")
    if "speed_rules" in body:
        body["speed_rules"] = sanitize_rules(body["speed_rules"])
    updated = DB.update_settings(body)
    WORKER.wakeup.set()
    BROADCASTER.publish("settings_updated", updated)
    return {"settings": updated}


@app.post("/api/rules/preview")
async def api_preview_rules(request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    rules = body.get("speed_rules")
    default_speed = body.get("default_movie_speed")
    items = await anyio.to_thread.run_sync(
        lambda: SYNCER.preview_rules(rules=rules, default_speed=default_speed)
    )
    return {"items": items}


@app.post("/api/rules/apply")
async def api_apply_rules(request: Request):
    scope = "unabridged"
    try:
        body = await request.json()
        if body.get("scope") in ("unabridged", "all"):
            scope = body["scope"]
    except Exception:
        pass
    res = await anyio.to_thread.run_sync(lambda: SYNCER.apply_rules(scope=scope))
    return res


@app.post("/api/sync")
async def api_trigger_sync():
    res = await anyio.to_thread.run_sync(SYNCER.sync_all)
    return res


@app.post("/api/webhook/{kind}")
async def api_webhook(kind: str, request: Request):
    """Receives Radarr/Sonarr 'On Download / On Upgrade' webhooks to trigger
    immediate sync instead of waiting for the periodic poll."""
    if kind not in CONFIG["sources"]:
        raise HTTPException(404, f"{kind} not configured")
    threading.Thread(target=SYNCER.sync_all, daemon=True).start()
    return {"status": "sync_triggered"}


# --- static SPA & brand assets ---------------------------------------------

if ASSETS_DIR.is_dir():
    app.mount("/assets-brand", StaticFiles(directory=str(ASSETS_DIR)), name="brand-assets")

if (STATIC_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="ui-assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(404, "API endpoint not found")
    if STATIC_DIR.is_dir():
        candidate = (STATIC_DIR / full_path).resolve()
        if full_path and candidate.is_file() and STATIC_DIR.resolve() in candidate.parents:
            return FileResponse(str(candidate))
        index = STATIC_DIR / "index.html"
        if index.is_file():
            return FileResponse(str(index))
    return JSONResponse({"service": "abridgerr", "ui": "not built yet"})


def main():
    global CONFIG, DB, BROADCASTER, WORKER, SYNCER, MOVIELENS_CLIENT, MOVIELENS_SYNCER, RT_CLIENT, RT_SYNCER
    CONFIG = load_config()
    CONFIG["config_dir"].mkdir(parents=True, exist_ok=True)
    CONFIG["scratch"].mkdir(parents=True, exist_ok=True)
    for root in CONFIG["root_folders"].values():
        root.mkdir(parents=True, exist_ok=True)

    studio_cards_dir = CONFIG["config_dir"] / "studio_cards"
    studio_cards_dir.mkdir(parents=True, exist_ok=True)
    DB = Database(CONFIG["config_dir"] / "abridgerr.db", env_defaults=CONFIG["env_defaults"])
    BROADCASTER = EventBroadcaster()
    WORKER = EncodeWorker(
        DB, CONFIG["scratch"], CONFIG["root_folders"], BROADCASTER,
        studio_cards_dir=studio_cards_dir,
    )
    MOVIELENS_CLIENT = MovieLensClient(CONFIG["movielens_cookies_file"])
    MOVIELENS_SYNCER = MovieLensSyncer(DB, MOVIELENS_CLIENT, BROADCASTER)
    RT_CLIENT = RottenTomatoesClient()
    RT_SYNCER = RottenTomatoesSyncer(DB, RT_CLIENT, BROADCASTER)
    SYNCER = LibrarySyncer(
        DB, CONFIG["sources"], CONFIG["root_folders"], CONFIG["config_dir"],
        WORKER, BROADCASTER, extra_args=CONFIG["extra_args"],
        movielens_syncer=MOVIELENS_SYNCER, rt_syncer=RT_SYNCER,
    )
    MOVIELENS_SYNCER.on_movie_updated = SYNCER.maybe_resolve_and_queue_movie
    RT_SYNCER.on_movie_updated = SYNCER.maybe_resolve_and_queue_movie
    WORKER.on_movie_analyzed = SYNCER.maybe_resolve_and_queue_movie

    WORKER.start()
    SYNCER.start()

    for kind, client in CONFIG["sources"].items():
        log(f"{kind}: reading {client.url} -> writing to {CONFIG['root_folders'][kind]}")
    log(f"scratch: {CONFIG['scratch']}")
    if MOVIELENS_CLIENT.is_configured():
        log(f"movielens: enabled via {CONFIG['movielens_cookies_file']}")
    log(f"Web UI listening on http://0.0.0.0:{CONFIG['port']}/")

    server = uvicorn.Server(
        uvicorn.Config(app, host="0.0.0.0", port=CONFIG["port"], log_level="warning")
    )
    api_thread = threading.Thread(target=server.run, daemon=True)
    api_thread.start()

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()

    log("Shutting down...")
    SYNCER.stop()
    MOVIELENS_SYNCER.stop()
    RT_SYNCER.stop()
    WORKER.stop()
    server.should_exit = True
    api_thread.join(5)
    DB.close()
    log("Stopped.")


if __name__ == "__main__":
    main()
