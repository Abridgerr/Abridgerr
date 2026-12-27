"""
sync.py -- Synchronizes movies and TV episodes from the user's source Radarr
and Sonarr instances into abridgerr's SQLite database, adopts legacy/existing
abridged files on first run, and automatically queues new or upgraded titles.
"""
from concurrent.futures import ThreadPoolExecutor
import errno
from fractions import Fraction
import os
from pathlib import Path, PurePosixPath
import shutil
import threading
import time

import arr
from abridge_core.activity import ACTIVITY_VERSION
from abridge_core.probe import get_duration, get_source_video_fps_fraction
from abridge_core.timeline import derive_speeds, remap_time_between_speeds, remap_time_from_bins
from db import ENCODE_SPEEDS, OUTPUT_SPEEDS
import migrate
from plex import read_abridged_watch_cursor, refresh_and_apply_plex_cursor
from rules import evaluate_movie_speed, rule_label, sanitize_rules

SONARR_SYNC_WORKERS = 8


def log(msg):
    print(f"[sync] {msg}", flush=True)


def _image_url(images, cover_type):
    for img in images or []:
        if (img.get("coverType") or "").lower() == cover_type:
            return img.get("url") or img.get("remoteUrl") or ""
    return ""


def _quality_name(file_obj):
    q = (file_obj.get("quality") or {}).get("quality") or {}
    return q.get("name") or ""


def _extract_ratings(entry):
    """Extract (primary_rating, imdb_rating, imdb_votes, rt_critics) from a
    Radarr movie or Sonarr series payload."""
    ratings = entry.get("ratings") or {}
    if not isinstance(ratings, dict):
        return 0.0, None, 0, None
    # Sonarr shape: {"votes": 428179, "value": 8.4}
    if "value" in ratings:
        val = float(ratings.get("value") or 0)
        votes = int(ratings.get("votes") or 0)
        imdb_r = round(val, 1) if val > 0 else None
        return val, imdb_r, votes, None
    # Radarr shape: {"imdb": {"votes": ..., "value": ...}, "rottenTomatoes": {"value": ...}, ...}
    imdb = ratings.get("imdb") if isinstance(ratings.get("imdb"), dict) else {}
    rt = ratings.get("rottenTomatoes") if isinstance(ratings.get("rottenTomatoes"), dict) else {}
    imdb_val = float(imdb.get("value") or 0)
    imdb_r = round(imdb_val, 1) if imdb_val > 0 else None
    imdb_votes = int(imdb.get("votes") or 0)
    rt_val = rt.get("value")
    rt_critics = int(round(float(rt_val))) if (rt_val is not None and float(rt_val) > 0) else None
    primary = 0.0
    for key in ("imdb", "tmdb", "metacritic", "rottenTomatoes"):
        sub = ratings.get(key)
        if isinstance(sub, dict) and sub.get("value"):
            primary = float(sub["value"])
            break
    return primary, imdb_r, imdb_votes, rt_critics


_ABRIDGED_EXTS = (".mkv", ".mp4")
_ABRIDGED_CODECS = ("hevc", "h264")
_SIDECAR_SUB_EXTS = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx")


def build_movie_original_path(root_folder, movie):
    """Mirrors the untouched original filename under MOVIES_OUTPUT_DIR for 1x hardlinking."""
    rel = (movie.get("source_rel_path") or movie.get("source_path") or "").strip()
    name = PurePosixPath(rel).name if rel else f"{movie['title']} ({movie['year']}).mkv"
    folder = movie.get("source_folder") or f"{movie['title']} ({movie['year']})"
    return str(Path(root_folder) / folder / name)


def build_episode_original_path(root_folder, series, episode):
    """Mirrors the untouched original filename under SHOWS_OUTPUT_DIR for 1x hardlinking."""
    rel = PurePosixPath(episode.get("source_rel_path") or episode.get("source_path") or "")
    name = rel.name or f"episode_{episode['source_file_id']}.mkv"
    show_folder = series.get("source_folder") or series["title"]
    rel_parent = str(rel.parent)
    if rel_parent in ("", "."):
        return str(Path(root_folder) / show_folder / name)
    return str(Path(root_folder) / show_folder / rel_parent / name)


def _link_or_symlink(src, dst):
    """Creates a zero-byte hardlink from `src` to `dst` (never mutating `src`).
    Falls back to a symlink only if source and output are on different filesystems."""
    src_p = Path(src)
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if dst_p.exists() or dst_p.is_symlink():
        try:
            if not dst_p.is_symlink() and os.path.samefile(src_p, dst_p):
                return "hardlink"
        except OSError:
            pass
        dst_p.unlink(missing_ok=True)
    try:
        os.link(str(src_p), str(dst_p))
        return "hardlink"
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        log(f"Cross-filesystem link for {dst_p.name} (EXDEV); falling back to symlink.")
        os.symlink(str(src_p), str(dst_p))
        return "symlink"


def _link_sidecar_subs(src_video, dst_video):
    """Hardlinks any sibling external subtitle files matching the source video stem."""
    src_p = Path(src_video)
    dst_p = Path(dst_video)
    if not src_p.parent.is_dir():
        return
    stem = src_p.stem
    try:
        for cand in src_p.parent.iterdir():
            if not cand.is_file() or cand.suffix.lower() not in _SIDECAR_SUB_EXTS:
                continue
            if cand.stem == stem or cand.name.startswith(stem + "."):
                try:
                    _link_or_symlink(cand, dst_p.parent / cand.name)
                except OSError:
                    pass
    except OSError:
        pass


def unlink_original_with_sidecars(path):
    """Unlinks a video file/hardlink/symlink and any matching sidecar subtitles in its folder."""
    if not path:
        return
    p = Path(path)
    stem = p.stem
    parent = p.parent
    try:
        if p.is_file() or p.is_symlink():
            p.unlink()
    except OSError:
        pass
    if parent.is_dir():
        try:
            for cand in parent.iterdir():
                if (cand.is_file() or cand.is_symlink()) and cand.suffix.lower() in _SIDECAR_SUB_EXTS:
                    if cand.stem == stem or cand.name.startswith(stem + "."):
                        try:
                            cand.unlink(missing_ok=True)
                        except OSError:
                            pass
        except OSError:
            pass


def build_movie_target_path(root_folder, movie, speed, video_codec="hevc"):
    """Mirrors the source movie's folder under MOVIES_OUTPUT_DIR using
    ORIGINAL_NAME.ABRIDGED.<SPEED>.<CODEC>.mkv."""
    rel = (movie.get("source_rel_path") or movie.get("source_path") or "").strip()
    base = PurePosixPath(rel).stem if rel else (movie.get("source_scene_name") or "").strip()
    title = arr.release_title(base, speed, video_codec=video_codec)
    folder = movie.get("source_folder") or f"{movie['title']} ({movie['year']})"
    return str(Path(root_folder) / folder / f"{title}.mkv")


def build_episode_target_path(root_folder, series, episode, speed, video_codec="hevc"):
    """Mirrors the source show/season folder under SHOWS_OUTPUT_DIR using
    ORIGINAL_NAME.ABRIDGED.<SPEED>.<CODEC>.mkv."""
    rel = PurePosixPath(episode.get("source_rel_path") or episode.get("source_path") or "")
    base = rel.stem or (episode.get("source_scene_name") or "").strip()
    title = arr.release_title(base, speed, video_codec=video_codec)
    show_folder = series.get("source_folder") or series["title"]
    rel_parent = str(rel.parent)
    if rel_parent in ("", "."):
        return str(Path(root_folder) / show_folder / f"{title}.mkv")
    return str(Path(root_folder) / show_folder / rel_parent / f"{title}.mkv")


def hidden_cached_path(path):
    """Returns the dot-prefixed hidden cache path in the same directory so
    Plex/Jellyfin ignore alternate speed versions while keeping them instant to swap."""
    p = Path(path)
    return p.parent / f".{p.name}"


def _candidate_target_variants(target_path):
    """Yields visible Path candidates for `target_path` in priority order:
    exact target (.ABRIDGED.<SPEED>.<CODEC>), alternate codec token, and legacy
    naming variants across .mkv/.mp4."""
    base = Path(target_path)
    stem = base.stem
    parent = base.parent
    stems = [stem]
    for sp in ("LIGHT", "MEDIUM", "HEAVY"):
        for c_cur, c_alt in (("HEVC", "H264"), ("H264", "HEVC")):
            suffix = f".ABRIDGED.{sp}.{c_cur}"
            if stem.endswith(suffix):
                prefix = stem[:-len(suffix)]
                stems.append(f"{prefix}.ABRIDGED.{sp}.{c_alt}")
                stems.append(f"{prefix}.{c_cur}.ABRIDGED-{sp}")
                stems.append(f"{prefix}.{c_alt}.ABRIDGED-{sp}")
                stems.append(f"{prefix}.ABRIDGED-{sp}")
                break
    seen = set()
    for st in stems:
        for ext in _ABRIDGED_EXTS:
            cand = parent / f"{st}{ext}"
            if cand not in seen:
                seen.add(cand)
                yield cand


def _find_cached_hidden_pair(target_path):
    """Finds an existing hidden dotfile matching `target_path` (checking exact
    codec + `.mkv` first, then alternate codec and legacy naming).
    Returns `(hidden_path, visible_path)` or `(None, None)`."""
    for vis in _candidate_target_variants(target_path):
        hid = hidden_cached_path(vis)
        if hid.is_file():
            return hid, vis
    return None, None


def _prune_empty_parents(start_dir, root_folder):
    if not root_folder:
        return
    root = Path(root_folder).resolve()
    parent = Path(start_dir)
    while parent != root and root in parent.parents:
        try:
            if not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
            else:
                break
        except OSError:
            break


def _cleanup_abridged_file(path, root_folder):
    """Deletes an abridged/original output file (plus any sidecar subs) and prunes empty parents."""
    if not path:
        return
    p = Path(path)
    unlink_original_with_sidecars(p)
    _prune_empty_parents(p.parent, root_folder)


def list_cached_movie_speeds(root_folder, movie):
    """Returns speeds (excluding the active output_speed) whose hidden dotfile
    version currently exists on disk for this movie's source file."""
    if not root_folder or not movie:
        return []
    if movie.get("abridged_source_file_id") and movie.get("source_file_id") and movie["abridged_source_file_id"] != movie["source_file_id"]:
        return []
    active_speed = (movie.get("output_speed") or "").lower()
    cached = []
    for sp in ENCODE_SPEEDS:
        if sp == active_speed and movie.get("output_path") and Path(movie["output_path"]).is_file():
            continue
        tp = build_movie_target_path(root_folder, movie, sp)
        hid, _ = _find_cached_hidden_pair(tp)
        if hid is not None:
            cached.append(sp)
    return cached


def list_cached_episode_speeds(root_folder, series, episode):
    if not root_folder or not series or not episode:
        return []
    if episode.get("abridged_source_file_id") and episode.get("source_file_id") and episode["abridged_source_file_id"] != episode["source_file_id"]:
        return []
    active_speed = (episode.get("output_speed") or "").lower()
    cached = []
    for sp in ENCODE_SPEEDS:
        if sp == active_speed and episode.get("output_path") and Path(episode["output_path"]).is_file():
            continue
        tp = build_episode_target_path(root_folder, series, episode, sp)
        hid, _ = _find_cached_hidden_pair(tp)
        if hid is not None:
            cached.append(sp)
    return cached


def cleanup_hidden_movie_versions(root_folder, movie):
    """Deletes all hidden dotfile speed versions (.mkv and legacy .mp4) for a movie."""
    if not root_folder or not movie:
        return
    candidates = set()
    for sp in ENCODE_SPEEDS:
        for vis in _candidate_target_variants(build_movie_target_path(root_folder, movie, sp)):
            candidates.add(hidden_cached_path(vis))
    if movie.get("output_path"):
        out_dir = Path(movie["output_path"]).parent
        if out_dir.is_dir():
            for p in out_dir.iterdir():
                if p.is_file() and p.name.startswith(".") and p.suffix.lower() in _ABRIDGED_EXTS:
                    candidates.add(p)
    folder = movie.get("source_folder")
    if folder:
        fdir = Path(root_folder) / folder
        if fdir.is_dir():
            for p in fdir.iterdir():
                if p.is_file() and p.name.startswith(".") and p.suffix.lower() in _ABRIDGED_EXTS:
                    candidates.add(p)
    for p in candidates:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def cleanup_hidden_episode_versions(root_folder, series, episode):
    """Deletes hidden dotfile speed versions belonging strictly to this episode."""
    if not root_folder or not series or not episode:
        return
    for sp in ENCODE_SPEEDS:
        for vis in _candidate_target_variants(build_episode_target_path(root_folder, series, episode, sp)):
            try:
                hidden_cached_path(vis).unlink(missing_ok=True)
            except OSError:
                pass


def cleanup_all_movie_versions(root_folder, movie):
    """Deletes the active abridged movie AND all hidden cached speed versions,
    then prunes the empty movie directory."""
    if not movie:
        return
    cleanup_hidden_movie_versions(root_folder, movie)
    _cleanup_abridged_file(movie.get("output_path"), root_folder)
    if root_folder and movie.get("source_folder"):
        _prune_empty_parents(Path(root_folder) / movie["source_folder"], root_folder)


def cleanup_all_episode_versions(root_folder, series, episode):
    if not episode:
        return
    if series:
        cleanup_hidden_episode_versions(root_folder, series, episode)
    _cleanup_abridged_file(episode.get("output_path"), root_folder)


def compute_remapped_cursor_ms(old_offset_ms, old_speed, new_speed, db=None,
                               source_path=None, timeline_bins=None, duration_sec=0.0,
                               segments=None, speeds=None):
    """Computes the exact matching timestamp (in ms) in `new_speed` for a Plex
    watch cursor read from `old_speed`. Uses exact segments when available,
    falling back to cached probe segments or 160-bin dialog timeline."""
    if old_offset_ms is None or old_offset_ms <= 0 or not old_speed or not new_speed or old_speed == new_speed:
        return None
    t_old_sec = float(old_offset_ms) / 1000.0

    # Check probe cache if segments/speeds were not supplied directly by the encode
    if (not segments or not speeds) and db is not None and source_path:
        p = Path(source_path)
        if p.is_file():
            try:
                st = p.stat()
                cached = db.get_probe_cache(str(p), st.st_mtime, st.st_size)
                if cached:
                    segments = segments or cached.get("segments")
                    speeds = speeds or cached.get("speeds")
                    if not timeline_bins:
                        timeline_bins = cached.get("timeline")
                    if not duration_sec:
                        duration_sec = float(cached.get("duration_sec") or 0.0)
            except OSError:
                pass

    if speeds and all(k in speeds for k in ("dialog", "medium", "heavy")):
        d_spd, m_spd, h_spd = float(speeds["dialog"]), float(speeds["medium"]), float(speeds["heavy"])
    else:
        fps_frac = Fraction(24000, 1001)
        if source_path and Path(source_path).is_file():
            try:
                fps_frac = get_source_video_fps_fraction(str(source_path))
            except Exception:
                pass
        d_spd, m_spd, h_spd = derive_speeds(fps_frac)

    if segments:
        new_sec = remap_time_between_speeds(t_old_sec, old_speed, new_speed, segments, d_spd, m_spd, h_spd)
        return int(round(new_sec * 1000.0))

    if timeline_bins and duration_sec > 0:
        new_sec = remap_time_from_bins(
            t_old_sec, old_speed, new_speed, timeline_bins, duration_sec, d_spd, m_spd, h_spd
        )
        return int(round(new_sec * 1000.0))

    return None


class LibrarySyncer:
    def __init__(self, db, sources, root_folders, config_dir, worker, broadcaster=None, extra_args=None, movielens_syncer=None, rt_syncer=None):
        self.db = db
        self.sources = sources  # {"radarr": ArrClient, "sonarr": ArrClient}
        self.root_folders = root_folders  # {"radarr": Path, "sonarr": Path}
        self.config_dir = Path(config_dir)
        self.worker = worker
        self.broadcaster = broadcaster
        self.extra_args = extra_args or {}  # {"radarr": [...], "sonarr": [...]}
        self.movielens_syncer = movielens_syncer
        self.rt_syncer = rt_syncer
        self._sync_lock = threading.Lock()
        self._stop = threading.Event()
        self.last_sync_at = None
        self.last_sync_error = ""
        self.syncing = False

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        # Small initial delay so FastAPI starts accepting requests immediately
        self._stop.wait(1.0)
        while not self._stop.is_set():
            try:
                self.sync_all()
            except Exception as e:
                log(f"[!] Periodic sync failed: {e}")
            interval = max(1, int(self.db.get_settings().get("sync_interval_minutes", 5))) * 60
            self._stop.wait(interval)

    def sync_all(self):
        if not self._sync_lock.acquire(blocking=False):
            return {"status": "already_running"}
        self.syncing = True
        self._broadcast("sync", {"syncing": True})
        errors = []
        migrated = self.db.get_meta("legacy_migrated") == "1"
        legacy_radarr = None if migrated else migrate.read_legacy_radarr_state(self.config_dir)
        legacy_sonarr = None if migrated else migrate.read_legacy_sonarr_state(self.config_dir)
        radarr_ok = True
        sonarr_ok = True
        try:
            if "radarr" in self.sources:
                try:
                    self._sync_radarr(legacy_radarr)
                except Exception as e:
                    radarr_ok = False
                    errors.append(f"radarr: {e}")
                    log(f"[!] Radarr sync failed: {e}")
            if "sonarr" in self.sources:
                try:
                    self._sync_sonarr(legacy_sonarr)
                except Exception as e:
                    sonarr_ok = False
                    errors.append(f"sonarr: {e}")
                    log(f"[!] Sonarr sync failed: {e}")
            if not migrated and radarr_ok and sonarr_ok:
                self.db.set_meta("legacy_migrated", "1")
                log("Completed initial migration/adoption of legacy state and existing files.")
            self.last_sync_at = time.time()
            self.last_sync_error = "; ".join(errors)
            if radarr_ok and self.movielens_syncer is not None:
                self.movielens_syncer.trigger_async()
            if (radarr_ok or sonarr_ok) and self.rt_syncer is not None:
                self.rt_syncer.trigger_async()
            return {"status": "ok" if not errors else "partial", "errors": errors}
        finally:
            self.syncing = False
            self._sync_lock.release()
            self._broadcast("sync", {"syncing": False, "last_sync_at": self.last_sync_at,
                                     "error": self.last_sync_error})
            self._broadcast("library_updated", {})

    def _broadcast(self, event, data):
        if self.broadcaster:
            self.broadcaster.publish(event, data)

    def get_cached_movie_speeds(self, tmdb_id):
        movie = self.db.get_movie(tmdb_id)
        if not movie:
            return []
        return list_cached_movie_speeds(self.root_folders.get("radarr"), movie)

    def _try_instant_swap_movie(self, movie, speed, target_path):
        """If a hidden cached dotfile already exists for `speed` and the same
        source_file_id, swaps it into place immediately and remaps Plex cursor."""
        hidden_target, visible_target = _find_cached_hidden_pair(target_path)
        if hidden_target is None:
            return False
        target_path = str(visible_target)
        if (
            movie.get("abridged_source_file_id")
            and movie.get("source_file_id")
            and movie["abridged_source_file_id"] != movie["source_file_id"]
        ):
            return False

        tmdb_id = movie["tmdb_id"]
        root = self.root_folders.get("radarr")
        settings = self.db.get_settings()
        old_output = movie.get("output_path") or ""
        old_speed = (movie.get("output_speed") or "").lower()

        self.db.cancel_queued_for_media("movie", tmdb_id, job_type="encode")
        self.worker.cancel_if_running("movie", tmdb_id, job_type="encode")

        old_cursor = None
        if old_speed in OUTPUT_SPEEDS and old_speed != speed and old_output:
            old_cursor = read_abridged_watch_cursor(
                settings, "movie", root, old_output, tmdb_id=tmdb_id
            )

        # Hide current visible abridged file (or unlink if Original hardlink), reveal cached target file
        if old_output and old_output != str(target_path) and (Path(old_output).is_file() or Path(old_output).is_symlink()):
            if old_speed == "original":
                unlink_original_with_sidecars(old_output)
            else:
                os.replace(old_output, str(hidden_cached_path(old_output)))
        os.replace(str(hidden_target), str(target_path))

        out_size = Path(target_path).stat().st_size
        abridged_min = None
        if movie.get("runtimes") and movie["runtimes"].get(speed):
            abridged_min = movie["runtimes"][speed]
        else:
            try:
                abridged_min = round(get_duration(str(target_path)) / 60.0, 2)
            except Exception:
                pass

        self.db.update_movie(
            tmdb_id,
            status="completed",
            output_path=str(target_path),
            output_size=out_size,
            output_speed=speed,
            abridged_source_file_id=movie.get("source_file_id"),
            abridged_runtime_min=abridged_min,
            last_error="",
        )

        new_offset_ms = None
        if old_cursor:
            new_offset_ms = compute_remapped_cursor_ms(
                old_cursor["view_offset_ms"],
                old_speed,
                speed,
                db=self.db,
                source_path=movie.get("source_path"),
                timeline_bins=movie.get("timeline"),
                duration_sec=float(movie.get("runtime_min") or 0) * 60.0,
            )

        threading.Thread(
            target=refresh_and_apply_plex_cursor,
            kwargs=dict(
                settings=settings,
                media_type="movie",
                root_folder=root,
                target_path=str(target_path),
                old_cursor=old_cursor,
                new_offset_ms=new_offset_ms,
                old_speed=old_speed,
                new_speed=speed,
                tmdb_id=tmdb_id,
                title=movie["title"],
            ),
            daemon=True,
        ).start()

        log(f"Instant-swapped {movie['title']} ({old_speed or 'cached'} -> {speed}) via cached dotfile")
        self._broadcast("jobs_updated", {})
        self._broadcast("library_updated", {"tmdb_id": tmdb_id})
        return True

    def _try_instant_swap_episode(self, series, ep, speed, target_path):
        hidden_target, visible_target = _find_cached_hidden_pair(target_path)
        if hidden_target is None:
            return False
        target_path = str(visible_target)
        if (
            ep.get("abridged_source_file_id")
            and ep.get("source_file_id")
            and ep["abridged_source_file_id"] != ep["source_file_id"]
        ):
            return False

        fid = ep["source_file_id"]
        root = self.root_folders.get("sonarr")
        settings = self.db.get_settings()
        old_output = ep.get("output_path") or ""
        old_speed = (ep.get("output_speed") or "").lower()

        self.db.cancel_queued_for_media("episode", fid, job_type="encode")
        self.worker.cancel_if_running("episode", fid, job_type="encode")

        ep_num = ep["episode_numbers"][0] if ep.get("episode_numbers") else None
        old_cursor = None
        if old_speed in OUTPUT_SPEEDS and old_speed != speed and old_output:
            old_cursor = read_abridged_watch_cursor(
                settings, "episode", root, old_output,
                tvdb_id=ep["tvdb_id"], show_folder=series.get("source_folder"),
                season=ep.get("season_number"), episode=ep_num,
            )

        if old_output and old_output != str(target_path) and (Path(old_output).is_file() or Path(old_output).is_symlink()):
            if old_speed == "original":
                unlink_original_with_sidecars(old_output)
            else:
                os.replace(old_output, str(hidden_cached_path(old_output)))
        os.replace(str(hidden_target), str(target_path))

        out_size = Path(target_path).stat().st_size
        abridged_min = None
        if ep.get("runtimes") and ep["runtimes"].get(speed):
            abridged_min = ep["runtimes"][speed]
        else:
            try:
                abridged_min = round(get_duration(str(target_path)) / 60.0, 2)
            except Exception:
                pass

        self.db.update_episode_file(
            fid,
            status="completed",
            output_path=str(target_path),
            output_size=out_size,
            output_speed=speed,
            abridged_source_file_id=ep.get("source_file_id"),
            abridged_runtime_min=abridged_min,
            last_error="",
        )

        new_offset_ms = None
        if old_cursor:
            new_offset_ms = compute_remapped_cursor_ms(
                old_cursor["view_offset_ms"],
                old_speed,
                speed,
                db=self.db,
                source_path=ep.get("source_path"),
                timeline_bins=ep.get("timeline"),
                duration_sec=float(ep.get("runtime_min") or 0) * 60.0,
            )

        threading.Thread(
            target=refresh_and_apply_plex_cursor,
            kwargs=dict(
                settings=settings,
                media_type="episode",
                root_folder=root,
                target_path=str(target_path),
                old_cursor=old_cursor,
                new_offset_ms=new_offset_ms,
                old_speed=old_speed,
                new_speed=speed,
                tvdb_id=ep["tvdb_id"],
                show_folder=series.get("source_folder"),
                season=ep.get("season_number"),
                episode=ep_num,
                title=f"{series['title']} S{ep['season_number']:02d}E{(ep_num or 0):02d}",
            ),
            daemon=True,
        ).start()

        log(f"Instant-swapped {series['title']} episode #{fid} ({old_speed or 'cached'} -> {speed})")
        self._broadcast("jobs_updated", {})
        self._broadcast("library_updated", {"tvdb_id": ep["tvdb_id"]})
        return True

    def link_original_movie(self, tmdb_id, purge_cache=False):
        """Hardlinks the untouched source movie into MOVIES_OUTPUT_DIR at 1x speed,
        hiding any active abridged encode as a cached dotfile and remapping Plex's
        live watch cursor to the exact same frame in Original (1x)."""
        movie = self.db.get_movie(tmdb_id)
        if not movie or not movie.get("source_present") or not movie.get("source_path"):
            return None
        src_path = Path(movie["source_path"])
        if not src_path.is_file():
            self.db.update_movie(tmdb_id, status="failed", last_error=f"Source file not found: {src_path}")
            return None
        root = self.root_folders.get("radarr")
        if not root:
            return None
        target_path = build_movie_original_path(root, movie)
        settings = self.db.get_settings()

        self.db.cancel_queued_for_media("movie", tmdb_id, job_type="encode")
        self.worker.cancel_if_running("movie", tmdb_id, job_type="encode")

        if purge_cache:
            cleanup_hidden_movie_versions(root, movie)

        old_output = movie.get("output_path") or ""
        old_speed = (movie.get("output_speed") or "").lower()

        if (
            not purge_cache
            and movie["status"] == "completed"
            and old_speed == "original"
            and old_output == target_path
            and (Path(target_path).is_file() or Path(target_path).is_symlink())
            and movie.get("abridged_source_file_id") == movie.get("source_file_id")
        ):
            return movie

        old_cursor = None
        if old_speed in OUTPUT_SPEEDS and old_speed != "original" and old_output:
            old_cursor = read_abridged_watch_cursor(
                settings, "movie", root, old_output, tmdb_id=tmdb_id
            )

        # Hide previous abridged speed as dotfile (instant switch-back) or unlink stale original
        if old_output and old_output != target_path and (Path(old_output).is_file() or Path(old_output).is_symlink()):
            if not purge_cache and old_speed in ENCODE_SPEEDS:
                os.replace(old_output, str(hidden_cached_path(old_output)))
            else:
                unlink_original_with_sidecars(old_output)

        link_kind = _link_or_symlink(src_path, target_path)
        _link_sidecar_subs(src_path, target_path)

        updated = self.db.update_movie(
            tmdb_id,
            status="completed",
            output_path=str(target_path),
            output_size=0,
            output_speed="original",
            abridged_source_file_id=movie.get("source_file_id"),
            abridged_runtime_min=movie.get("runtime_min") or None,
            last_error="",
        )

        new_offset_ms = None
        if old_cursor:
            new_offset_ms = compute_remapped_cursor_ms(
                old_cursor["view_offset_ms"],
                old_speed,
                "original",
                db=self.db,
                source_path=str(src_path),
                timeline_bins=movie.get("timeline"),
                duration_sec=float(movie.get("runtime_min") or 0) * 60.0,
            )

        threading.Thread(
            target=refresh_and_apply_plex_cursor,
            kwargs=dict(
                settings=settings,
                media_type="movie",
                root_folder=root,
                target_path=str(target_path),
                old_cursor=old_cursor,
                new_offset_ms=new_offset_ms,
                old_speed=old_speed,
                new_speed="original",
                tmdb_id=tmdb_id,
                title=movie["title"],
            ),
            daemon=True,
        ).start()

        log(f"Linked original (1x {link_kind}) for {movie['title']} -> {Path(target_path).name}")
        self._broadcast("jobs_updated", {})
        self._broadcast("library_updated", {"tmdb_id": tmdb_id})
        return updated

    def link_original_episode(self, source_file_id, purge_cache=False):
        """Hardlinks the untouched source episode into SHOWS_OUTPUT_DIR at 1x speed,
        hiding any active abridged encode as a cached dotfile and remapping Plex's cursor."""
        ep = self.db.get_episode_file(source_file_id)
        if not ep or not ep.get("source_present") or not ep.get("source_path"):
            return None
        series = self.db.get_series_detail(ep["tvdb_id"])
        if not series:
            return None
        src_path = Path(ep["source_path"])
        if not src_path.is_file():
            self.db.update_episode_file(source_file_id, status="failed", last_error=f"Source file not found: {src_path}")
            return None
        root = self.root_folders.get("sonarr")
        if not root:
            return None
        target_path = build_episode_original_path(root, series, ep)
        settings = self.db.get_settings()

        self.db.cancel_queued_for_media("episode", source_file_id, job_type="encode")
        self.worker.cancel_if_running("episode", source_file_id, job_type="encode")

        if purge_cache:
            cleanup_hidden_episode_versions(root, series, ep)

        old_output = ep.get("output_path") or ""
        old_speed = (ep.get("output_speed") or "").lower()

        if (
            not purge_cache
            and ep["status"] == "completed"
            and old_speed == "original"
            and old_output == target_path
            and (Path(target_path).is_file() or Path(target_path).is_symlink())
            and ep.get("abridged_source_file_id") == ep.get("source_file_id")
        ):
            return ep

        ep_num = ep["episode_numbers"][0] if ep.get("episode_numbers") else None
        old_cursor = None
        if old_speed in OUTPUT_SPEEDS and old_speed != "original" and old_output:
            old_cursor = read_abridged_watch_cursor(
                settings, "episode", root, old_output,
                tvdb_id=ep["tvdb_id"], show_folder=series.get("source_folder"),
                season=ep.get("season_number"), episode=ep_num,
            )

        if old_output and old_output != target_path and (Path(old_output).is_file() or Path(old_output).is_symlink()):
            if not purge_cache and old_speed in ENCODE_SPEEDS:
                os.replace(old_output, str(hidden_cached_path(old_output)))
            else:
                unlink_original_with_sidecars(old_output)

        link_kind = _link_or_symlink(src_path, target_path)
        _link_sidecar_subs(src_path, target_path)

        updated = self.db.update_episode_file(
            source_file_id,
            status="completed",
            output_path=str(target_path),
            output_size=0,
            output_speed="original",
            abridged_source_file_id=ep.get("source_file_id"),
            abridged_runtime_min=ep.get("runtime_min") or None,
            last_error="",
        )

        new_offset_ms = None
        if old_cursor:
            new_offset_ms = compute_remapped_cursor_ms(
                old_cursor["view_offset_ms"],
                old_speed,
                "original",
                db=self.db,
                source_path=str(src_path),
                timeline_bins=ep.get("timeline"),
                duration_sec=float(ep.get("runtime_min") or 0) * 60.0,
            )

        threading.Thread(
            target=refresh_and_apply_plex_cursor,
            kwargs=dict(
                settings=settings,
                media_type="episode",
                root_folder=root,
                target_path=str(target_path),
                old_cursor=old_cursor,
                new_offset_ms=new_offset_ms,
                old_speed=old_speed,
                new_speed="original",
                tvdb_id=ep["tvdb_id"],
                show_folder=series.get("source_folder"),
                season=ep.get("season_number"),
                episode=ep_num,
                title=f"{series['title']} S{ep['season_number']:02d}E{(ep_num or 0):02d}",
            ),
            daemon=True,
        ).start()

        log(f"Linked original (1x {link_kind}) for {series['title']} episode #{source_file_id}")
        self._broadcast("jobs_updated", {})
        self._broadcast("library_updated", {"tvdb_id": ep["tvdb_id"]})
        return updated

    def queue_movie(self, tmdb_id, force=False, purge_cache=False):
        movie = self.db.get_movie(tmdb_id)
        if not movie or not movie.get("source_present") or not movie.get("source_path"):
            return None
        speed = movie["speed"]
        if speed not in ENCODE_SPEEDS:
            return None
        settings = self.db.get_settings()
        root = self.root_folders.get("radarr")
        target_path = build_movie_target_path(root, movie, speed, video_codec=settings.get("video_codec", "hevc"))

        if purge_cache or force:
            cleanup_hidden_movie_versions(root, movie)

        if (not force and movie["status"] == "completed"
                and movie.get("output_path") and Path(movie["output_path"]).is_file()
                and movie.get("abridged_source_file_id") == movie.get("source_file_id")
                and movie.get("output_speed") == speed):
            return None

        # Instant swap if the requested speed is already cached as a hidden dotfile
        if not force and not purge_cache and self._try_instant_swap_movie(movie, speed, target_path):
            return None

        lang = movie.get("lang_override") or movie.get("original_language")
        if not lang:
            self.db.update_movie(tmdb_id, status="failed",
                                 last_error="No original language on source and no language override set.")
            return None
        extra = list(self.extra_args.get("radarr", []))
        if movie.get("extra_args"):
            import shlex
            extra += shlex.split(movie["extra_args"])
        embed = settings["embed_subs"] if movie.get("embed_subs") is None else movie["embed_subs"]
        burn = settings["burn_subs"] if movie.get("burn_subs") is None else movie["burn_subs"]

        source_upgraded = bool(
            movie.get("abridged_source_file_id")
            and movie.get("source_file_id")
            and movie["abridged_source_file_id"] != movie["source_file_id"]
        )
        should_purge = bool(purge_cache or force or source_upgraded)

        # If this movie is already actively encoding with a different speed/settings (or force=True),
        # queue the replacement with elevated priority and cancel the running encode immediately.
        running = self.worker.get_running_job()
        replacing = bool(
            running
            and running.get("job_type", "encode") == "encode"
            and running["media_type"] == "movie"
            and str(running["media_key"]) == str(tmdb_id)
            and (
                force
                or running["speed"] != speed
                or running["target_path"] != target_path
                or running["lang"] != lang
                or running.get("audio_track") != movie.get("audio_track")
                or running.get("sub_track") != movie.get("sub_track")
                or bool(running.get("embed_subs", True)) != bool(embed)
                or bool(running.get("burn_subs", False)) != bool(burn)
            )
        )
        job = self.db.enqueue_job({
            "media_type": "movie",
            "media_key": str(tmdb_id),
            "title": f"{movie['title']} ({movie['year']})" if movie.get("year") else movie["title"],
            "subtitle": f"{speed.title()} · {movie.get('source_quality') or 'Movie'}",
            "poster_url": f"/api/artwork/radarr/{movie['source_id']}/poster",
            "source_path": movie["source_path"],
            "target_path": target_path,
            "speed": speed,
            "lang": lang,
            "audio_track": movie.get("audio_track"),
            "sub_track": movie.get("sub_track"),
            "embed_subs": embed,
            "burn_subs": burn,
            "cross_lang": settings["cross_lang_detection"],
            "purge_cache": should_purge,
            "extra_args": extra,
            "source_size": movie.get("source_size", 0),
            "priority": 5 if replacing else 0,
        }, replace_running=replacing)
        if replacing:
            self.worker.cancel_if_running("movie", tmdb_id, job_type="encode")
            self.db.update_movie(tmdb_id, status="queued", last_error="")
        elif not (running and running["id"] == job["id"]):
            self.db.update_movie(tmdb_id, status="queued", last_error="")
        self.worker.wakeup.set()
        self._broadcast("jobs_updated", {})
        return job

    def queue_episode(self, source_file_id, force=False, purge_cache=False):
        ep = self.db.get_episode_file(source_file_id)
        if not ep or not ep.get("source_present") or not ep.get("source_path"):
            return None
        speed = ep["effective_speed"]
        if speed not in ENCODE_SPEEDS:
            return None
        series = self.db.get_series_detail(ep["tvdb_id"])
        if not series:
            return None
        settings = self.db.get_settings()
        root = self.root_folders.get("sonarr")
        target_path = build_episode_target_path(root, series, ep, speed, video_codec=settings.get("video_codec", "hevc"))

        if purge_cache or force:
            cleanup_hidden_episode_versions(root, series, ep)

        if (not force and ep["status"] == "completed"
                and ep.get("output_path") and Path(ep["output_path"]).is_file()
                and ep.get("abridged_source_file_id") == ep.get("source_file_id")
                and ep.get("output_speed") == speed):
            return None

        if not force and not purge_cache and self._try_instant_swap_episode(series, ep, speed, target_path):
            return None

        lang = ep.get("lang_override") or series.get("lang_override") or series.get("original_language")
        if not lang:
            self.db.update_episode_file(source_file_id, status="failed",
                                        last_error="No original language on source series and no language override set.")
            return None
        eps_tag = "".join(f"E{n:02d}" for n in ep["episode_numbers"]) or "E00"
        ep_code = f"S{ep['season_number']:02d}{eps_tag}"
        should_purge = bool(purge_cache or force)
        running = self.worker.get_running_job()
        replacing = bool(
            running
            and running.get("job_type", "encode") == "encode"
            and running["media_type"] == "episode"
            and str(running["media_key"]) == str(source_file_id)
            and (
                force
                or running["speed"] != speed
                or running["target_path"] != target_path
                or running["lang"] != lang
                or running.get("audio_track") != ep.get("audio_track")
                or running.get("sub_track") != ep.get("sub_track")
            )
        )
        job = self.db.enqueue_job({
            "media_type": "episode",
            "media_key": str(source_file_id),
            "title": f"{series['title']} · {ep_code}",
            "subtitle": f"{speed.title()} · {ep.get('episode_title') or ep.get('source_quality') or 'Episode'}",
            "poster_url": f"/api/artwork/sonarr/{series['source_id']}/poster",
            "source_path": ep["source_path"],
            "target_path": target_path,
            "speed": speed,
            "lang": lang,
            "audio_track": ep.get("audio_track"),
            "sub_track": ep.get("sub_track"),
            "embed_subs": settings["embed_subs"],
            "burn_subs": settings["burn_subs"],
            "cross_lang": settings["cross_lang_detection"],
            "purge_cache": should_purge,
            "extra_args": list(self.extra_args.get("sonarr", [])),
            "source_size": ep.get("source_size", 0),
            "priority": 5 if replacing else 0,
        }, replace_running=replacing)
        if replacing:
            self.worker.cancel_if_running("episode", source_file_id, job_type="encode")
            self.db.update_episode_file(source_file_id, status="queued", last_error="")
        elif not (running and running["id"] == job["id"]):
            self.db.update_episode_file(source_file_id, status="queued", last_error="")
        self.worker.wakeup.set()
        self._broadcast("jobs_updated", {})
        return job

    def queue_analyze_movie(self, tmdb_id):
        movie = self.db.get_movie(tmdb_id)
        if not movie or not movie.get("source_present") or not movie.get("source_path"):
            return None
        if not Path(movie["source_path"]).is_file():
            return None
        settings = self.db.get_settings()
        lang = movie.get("lang_override") or movie.get("original_language") or ""
        job = self.db.enqueue_job({
            "job_type": "analyze",
            "media_type": "movie",
            "media_key": str(tmdb_id),
            "title": f"{movie['title']} ({movie['year']})" if movie.get("year") else movie["title"],
            "subtitle": f"Analyze tracks & timeline · {movie.get('source_quality') or 'Movie'}",
            "poster_url": f"/api/artwork/radarr/{movie['source_id']}/poster",
            "source_path": movie["source_path"],
            "target_path": "",
            "speed": movie.get("speed") or "heavy",
            "lang": lang,
            "audio_track": movie.get("audio_track"),
            "sub_track": movie.get("sub_track"),
            "cross_lang": settings["cross_lang_detection"],
            "source_size": movie.get("source_size", 0),
            "priority": 10,
        })
        self.worker.wakeup.set()
        self._broadcast("jobs_updated", {})
        return job

    def queue_analyze_episode(self, source_file_id):
        ep = self.db.get_episode_file(source_file_id)
        if not ep or not ep.get("source_present") or not ep.get("source_path"):
            return None
        series = self.db.get_series_detail(ep["tvdb_id"])
        if not series:
            return None
        settings = self.db.get_settings()
        lang = ep.get("lang_override") or series.get("lang_override") or series.get("original_language") or ""
        eps_tag = "".join(f"E{n:02d}" for n in ep["episode_numbers"]) or "E00"
        ep_code = f"S{ep['season_number']:02d}{eps_tag}"
        job = self.db.enqueue_job({
            "job_type": "analyze",
            "media_type": "episode",
            "media_key": str(source_file_id),
            "title": f"{series['title']} · {ep_code}",
            "subtitle": f"Analyze tracks & timeline · {ep.get('episode_title') or ep.get('source_quality') or 'Episode'}",
            "poster_url": f"/api/artwork/sonarr/{series['source_id']}/poster",
            "source_path": ep["source_path"],
            "target_path": "",
            "speed": ep.get("effective_speed") or "heavy",
            "lang": lang,
            "audio_track": ep.get("audio_track"),
            "sub_track": ep.get("sub_track"),
            "cross_lang": settings["cross_lang_detection"],
            "source_size": ep.get("source_size", 0),
            "priority": 10,
        })
        self.worker.wakeup.set()
        self._broadcast("jobs_updated", {})
        return job

    def _get_cached_probe(self, source_path):
        if not source_path:
            return None
        p = Path(source_path)
        if not p.is_file():
            return None
        try:
            st = p.stat()
        except OSError:
            return None
        return self.db.get_probe_cache(str(p), st.st_mtime, st.st_size)

    def _has_fresh_probe(self, source_path):
        cached = self._get_cached_probe(source_path)
        if not cached or (cached.get("activity") or {}).get("version") != ACTIVITY_VERSION:
            return False
        if cached.get("needs_ocr") and not cached.get("ocr_attempted"):
            return False
        return True

    def _movielens_enabled(self):
        return bool(self.movielens_syncer and self.movielens_syncer.client.is_configured())

    def evaluate_movie_rules(self, movie, rules=None, default_speed=None):
        settings = self.db.get_settings()
        use_rules = sanitize_rules(settings.get("speed_rules") if rules is None else rules)
        def_sp = settings.get("default_movie_speed", "heavy") if default_speed is None else default_speed
        probe = self._get_cached_probe(movie.get("source_path"))
        fresh = self._has_fresh_probe(movie.get("source_path"))
        return evaluate_movie_speed(
            movie,
            use_rules,
            def_sp,
            probe=probe,
            movielens_enabled=self._movielens_enabled(),
            has_fresh_probe=fresh,
        )

    def maybe_resolve_and_queue_movie(self, tmdb_id):
        """Re-evaluates auto-speed rules for a non-manual idle movie once its
        MovieLens/RT/analysis signals arrive, then queues or skips it."""
        movie = self.db.get_movie(tmdb_id)
        if not movie or not movie.get("source_present") or movie.get("speed_manual"):
            return None
        settings = self.db.get_settings()
        if not settings.get("auto_abridge_movies", True):
            return None
        if movie["status"] not in ("idle", "skipped"):
            return None
        # Don't re-queue if already completed for this file
        if (
            movie.get("output_path")
            and Path(movie["output_path"]).is_file()
            and movie.get("abridged_source_file_id") == movie.get("source_file_id")
        ):
            return None

        resolved, matched, waiting_on = self.evaluate_movie_rules(movie)
        if waiting_on is not None:
            return None
        if resolved == "off":
            if movie["speed"] != "off" or movie["status"] != "skipped":
                self.db.update_movie(tmdb_id, speed="off", status="skipped")
                self._broadcast("library_updated", {"tmdb_id": tmdb_id})
            return None
        if movie["speed"] != resolved:
            self.db.update_movie(tmdb_id, speed=resolved, status="idle")
            if matched:
                log(f"Rule matched for {movie['title']}: {rule_label(matched)}")
        if resolved == "original":
            self.link_original_movie(tmdb_id)
            return None
        job = self.queue_movie(tmdb_id)
        self._broadcast("library_updated", {"tmdb_id": tmdb_id})
        return job

    def preview_rules(self, rules=None, default_speed=None):
        settings = self.db.get_settings()
        use_rules = sanitize_rules(settings.get("speed_rules") if rules is None else rules)
        def_sp = settings.get("default_movie_speed", "heavy") if default_speed is None else default_speed
        out = []
        for m in self.db.list_movies(sort="digital_release_desc"):
            if not m.get("source_present"):
                continue
            resolved, matched, waiting_on = self.evaluate_movie_rules(m, rules=use_rules, default_speed=def_sp)
            out.append({
                "tmdb_id": m["tmdb_id"],
                "title": m["title"],
                "year": m["year"],
                "current_speed": m["speed"],
                "speed_manual": bool(m.get("speed_manual")),
                "status": m["status"],
                "resolved_speed": resolved or def_sp,
                "matched_rule": rule_label(matched) if matched else f"Default → {def_sp.title()}",
                "waiting_on": waiting_on,
                "would_change": bool(resolved and resolved != m["speed"]),
            })
        return out

    def apply_rules(self, scope="unabridged"):
        """Applies current auto-speed rules to movies matching `scope`:
          - 'unabridged': non-manual movies without a completed abridged copy
          - 'all': every movie (overrides manual & re-encodes if speed changed)
        """
        updated = 0
        queued = 0
        for m in self.db.list_movies():
            if not m.get("source_present"):
                continue
            if scope != "all":
                if m.get("speed_manual") or m["status"] == "completed":
                    continue
            resolved, matched, waiting_on = self.evaluate_movie_rules(m)
            if waiting_on is not None or not resolved:
                continue
            if resolved == m["speed"] and m["status"] in ("completed", "queued", "encoding", "skipped"):
                continue
            self.db.update_movie(m["tmdb_id"], speed=resolved, speed_manual=0)
            updated += 1
            if resolved == "off":
                self.remove_movie_output(m["tmdb_id"])
            elif resolved == "original":
                self.link_original_movie(m["tmdb_id"])
            else:
                if self.queue_movie(m["tmdb_id"]):
                    queued += 1
        self._broadcast("library_updated", {})
        self._broadcast("jobs_updated", {})
        return {"updated": updated, "queued": queued}

    def queue_missing_movie_analyses(self, force=False):
        queued = 0
        for m in self.db.list_movies():
            if not m.get("source_present") or not m.get("source_path"):
                continue
            if not force and self._has_fresh_probe(m["source_path"]):
                continue
            if self.queue_analyze_movie(m["tmdb_id"]):
                queued += 1
        return queued

    def remove_movie_output(self, tmdb_id):
        movie = self.db.get_movie(tmdb_id)
        if not movie:
            return
        self.db.cancel_queued_for_media("movie", tmdb_id)
        self.worker.cancel_if_running("movie", tmdb_id)
        cleanup_all_movie_versions(self.root_folders.get("radarr"), movie)
        self.db.update_movie(
            tmdb_id, status="skipped", output_path="", output_size=0,
            output_speed="", abridged_source_file_id=None, abridged_runtime_min=None, last_error="",
        )

    def delete_movie_in_radarr(self, tmdb_id):
        movie = self.db.get_movie(tmdb_id)
        if not movie:
            return None
        radarr = self.sources.get("radarr")
        if radarr is None:
            raise RuntimeError("Radarr is not configured")
        self.db.cancel_queued_for_media("movie", tmdb_id, job_type=None)
        self.worker.cancel_if_running("movie", tmdb_id, job_type=None)
        radarr.delete_movie(movie["source_id"], delete_files=True, add_import_exclusion=True)
        cleanup_all_movie_versions(self.root_folders.get("radarr"), movie)
        try:
            (self.config_dir / "studio_cards" / f"{int(tmdb_id)}.jpg").unlink(missing_ok=True)
        except OSError:
            pass
        self.db.delete_movie(tmdb_id)
        self._broadcast("jobs_updated", {})
        self._broadcast("library_updated", {"tmdb_id": int(tmdb_id)})
        log(f"Deleted & added import exclusion in Radarr for {movie['title']} (tmdb={tmdb_id})")
        return {"deleted": True, "tmdb_id": int(tmdb_id), "title": movie["title"]}

    def remove_episode_output(self, source_file_id):
        ep = self.db.get_episode_file(source_file_id)
        if not ep:
            return
        series = self.db.get_series_detail(ep["tvdb_id"])
        self.db.cancel_queued_for_media("episode", source_file_id)
        self.worker.cancel_if_running("episode", source_file_id)
        cleanup_all_episode_versions(self.root_folders.get("sonarr"), series, ep)
        self.db.update_episode_file(
            source_file_id, status="skipped", output_path="", output_size=0,
            output_speed="", abridged_source_file_id=None, abridged_runtime_min=None, last_error="",
        )

    def _sync_radarr(self, legacy):
        source = self.sources["radarr"]
        root = self.root_folders["radarr"]
        settings = self.db.get_settings()
        default_speed = settings["default_movie_speed"]
        auto_abridge = settings["auto_abridge_movies"]

        raw_movies = [m for m in (source.movies() or []) if m.get("hasFile") and m.get("movieFile")]
        present_ids = set()
        for m in raw_movies:
            tmdb_id = int(m["tmdbId"])
            present_ids.add(tmdb_id)
            mf = m["movieFile"]
            source_folder = Path(m.get("path") or "").name or f"{m['title']} ({m.get('year', 0)})"
            existing = self.db.get_movie(tmdb_id)

            primary_r, imdb_r, imdb_votes, rt_critics = _extract_ratings(m)
            payload = {
                "tmdb_id": tmdb_id,
                "source_id": m["id"],
                "imdb_id": m.get("imdbId") or "",
                "title": m.get("title") or "Untitled",
                "sort_title": m.get("sortTitle") or m.get("title") or "",
                "year": m.get("year") or 0,
                "overview": m.get("overview") or "",
                "runtime_min": float(m.get("runtime") or 0),
                "genres": m.get("genres") or [],
                "rating": primary_r,
                "imdb_rating": imdb_r,
                "imdb_votes": imdb_votes,
                "rt_critics": rt_critics,
                "studio": m.get("studio") or "",
                "certification": m.get("certification") or "",
                "original_language": arr.original_language_alpha3(m) or "",
                "digital_release": m.get("digitalRelease") or "",
                "poster_url": _image_url(m.get("images"), "poster"),
                "fanart_url": _image_url(m.get("images"), "fanart"),
                "source_file_id": mf["id"],
                "source_path": mf.get("path") or "",
                "source_rel_path": mf.get("relativePath") or "",
                "source_folder": source_folder,
                "source_size": mf.get("size") or 0,
                "source_quality": _quality_name(mf),
                "source_scene_name": mf.get("sceneName") or "",
                "source_release_group": mf.get("releaseGroup") or "",
                "source_date_added": mf.get("dateAdded") or "",
            }

            if existing is None:
                # Adopt legacy Radarr state / existing file on disk if present
                leg = (legacy or {}).get("movies", {}).get(tmdb_id)
                is_excluded = legacy is not None and tmdb_id in legacy["excluded_tmdb_ids"]
                adopted = None
                if leg and leg.get("output_path"):
                    adopted = leg
                else:
                    adopted = migrate.scan_existing_movie_file(root, source_folder)

                if adopted:
                    chosen_speed = (leg or {}).get("speed") or adopted["output_speed"]
                    payload.update({
                        "speed": chosen_speed,
                        "speed_manual": True,
                        "lang_override": (leg or {}).get("lang_override"),
                        "runtimes": (leg or {}).get("runtimes"),
                        "status": "completed",
                        "output_path": adopted["output_path"],
                        "output_size": adopted["output_size"],
                        "output_speed": adopted["output_speed"],
                        "abridged_source_file_id": mf["id"],
                        "abridged_runtime_min": (
                            (leg or {}).get("runtimes", {}).get(adopted["output_speed"])
                            if (leg or {}).get("runtimes") else None
                        ),
                    })
                elif is_excluded:
                    payload["speed"] = "off"
                    payload["speed_manual"] = True
                    payload["status"] = "skipped"
                elif leg:
                    payload["speed"] = leg["speed"]
                    payload["speed_manual"] = True
                    payload["lang_override"] = leg.get("lang_override")
                    payload["runtimes"] = leg.get("runtimes")
                    payload["status"] = "skipped" if leg["speed"] == "off" else "idle"
                else:
                    if auto_abridge:
                        resolved, _, waiting_on = self.evaluate_movie_rules(payload)
                        payload["speed"] = resolved if resolved else default_speed
                        payload["speed_manual"] = False
                        payload["status"] = (
                            "skipped" if (resolved == "off" and waiting_on is None) else "idle"
                        )
                    else:
                        payload["speed"] = "off"
                        payload["speed_manual"] = False
                        payload["status"] = "skipped"

            movie = self.db.upsert_movie(payload)

            # Check if completed output file vanished on disk
            if movie["status"] == "completed" and movie.get("output_path") and not Path(movie["output_path"]).is_file():
                movie = self.db.update_movie(movie["tmdb_id"], status="idle", output_path="", output_size=0)

            # Auto-queue analysis for movies on disk that don't have a fresh probe yet
            if movie.get("source_path") and Path(movie["source_path"]).is_file() and not self._has_fresh_probe(movie["source_path"]):
                self.queue_analyze_movie(tmdb_id)

            # Evaluate auto-speed rules before queuing non-manual idle movies
            waiting_on = None
            if not movie.get("speed_manual") and auto_abridge and movie["status"] == "idle":
                resolved, matched, waiting_on = self.evaluate_movie_rules(movie)
                if waiting_on is None and resolved:
                    if resolved == "off":
                        movie = self.db.update_movie(tmdb_id, speed="off", status="skipped")
                    elif resolved != movie["speed"]:
                        movie = self.db.update_movie(tmdb_id, speed=resolved)
                        if matched:
                            log(f"Rule matched for {movie['title']}: {rule_label(matched)}")

            # Auto-queue / auto-link if enabled and idle or source file upgraded
            if waiting_on is None and movie["speed"] in OUTPUT_SPEEDS:
                upgraded = (
                    movie["status"] == "completed"
                    and movie.get("abridged_source_file_id") != movie.get("source_file_id")
                )
                if upgraded:
                    cleanup_hidden_movie_versions(root, movie)
                if movie["status"] == "idle" or upgraded:
                    if movie["speed"] == "original":
                        self.link_original_movie(tmdb_id, purge_cache=upgraded)
                    else:
                        self.queue_movie(tmdb_id, purge_cache=upgraded)

        removed = self.db.mark_missing_movies(present_ids)
        for r in removed:
            m_row = self.db.get_movie(r["tmdb_id"]) or r
            # Always unlink orphaned Original hardlinks when Radarr deletes the source so
            # disk space is actually freed; for encoded files obey delete_on_source_removed.
            if settings.get("delete_on_source_removed") or (m_row.get("output_speed") or "").lower() == "original":
                cleanup_all_movie_versions(root, m_row)
                self.db.update_movie(r["tmdb_id"], output_path="", output_size=0, output_speed="", status="skipped")

    def _sync_sonarr(self, legacy):
        source = self.sources["sonarr"]
        root = self.root_folders["sonarr"]
        settings = self.db.get_settings()
        default_speed = settings["default_show_speed"]
        auto_abridge = settings["auto_abridge_shows"]

        raw_series = [
            s for s in (source.series() or [])
            if (s.get("statistics") or {}).get("episodeFileCount", 0) > 0
        ]
        present_tvdb = {int(s["tvdbId"]) for s in raw_series}

        def _fetch_show(s):
            files = source.episode_files(s["id"]) or []
            episodes = source.episodes(s["id"]) or []
            return s, files, episodes

        fetched = []
        if raw_series:
            workers = min(SONARR_SYNC_WORKERS, len(raw_series))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                fetched = list(pool.map(_fetch_show, raw_series))

        for s, files, episodes in fetched:
            tvdb_id = int(s["tvdbId"])
            show_folder = Path(s.get("path") or "").name or s.get("title") or str(tvdb_id)
            existing_series = self.db.get_series_detail(tvdb_id)

            leg_series = (legacy or {}).get("series", {}).get(tvdb_id)
            is_excluded = legacy is not None and tvdb_id in legacy["excluded_tvdb_ids"]
            if existing_series is None:
                if is_excluded:
                    s_speed, s_auto = "off", False
                elif leg_series:
                    s_speed, s_auto = leg_series["speed"], leg_series["auto_abridge"]
                else:
                    s_speed = default_speed if auto_abridge else "off"
                    s_auto = auto_abridge
            else:
                s_speed = existing_series["speed"]
                s_auto = existing_series["auto_abridge"]

            s_primary_r, s_imdb_r, s_imdb_votes, _ = _extract_ratings(s)
            series_obj = self.db.upsert_series({
                "tvdb_id": tvdb_id,
                "source_id": s["id"],
                "imdb_id": s.get("imdbId") or "",
                "title": s.get("title") or "Untitled",
                "sort_title": s.get("sortTitle") or s.get("title") or "",
                "year": s.get("year") or 0,
                "overview": s.get("overview") or "",
                "runtime_min": float(s.get("runtime") or 0),
                "genres": s.get("genres") or [],
                "network": s.get("network") or "",
                "rating": s_primary_r,
                "imdb_rating": s_imdb_r,
                "imdb_votes": s_imdb_votes,
                "original_language": arr.original_language_alpha3(s) or "",
                "poster_url": _image_url(s.get("images"), "poster"),
                "fanart_url": _image_url(s.get("images"), "fanart"),
                "source_path": s.get("path") or "",
                "source_folder": show_folder,
                "speed": s_speed,
                "auto_abridge": s_auto,
                "lang_override": (leg_series or {}).get("lang_override") if existing_series is None else None,
            })

            eps_by_file = {}
            for e in episodes:
                fid = e.get("episodeFileId")
                if fid:
                    eps_by_file.setdefault(fid, []).append(e)
            for lst in eps_by_file.values():
                lst.sort(key=lambda e: (e.get("seasonNumber", 0), e.get("episodeNumber", 0)))

            present_fids = set()
            for f in files:
                fid = int(f["id"])
                present_fids.add(fid)
                ep_list = eps_by_file.get(fid, [])
                season_num = ep_list[0]["seasonNumber"] if ep_list else int(f.get("seasonNumber") or 0)
                ep_nums = [int(e["episodeNumber"]) for e in ep_list]
                ep_title = " / ".join(e.get("title") or "" for e in ep_list if e.get("title"))
                ep_overview = ep_list[0].get("overview") or "" if ep_list else ""
                air_date = ep_list[0].get("airDateUtc") or ep_list[0].get("airDate") or "" if ep_list else ""
                ep_runtime = float((ep_list[0].get("runtime") if ep_list else 0) or s.get("runtime") or 0)

                existing_ep = self.db.get_episode_file(fid)
                ep_payload = {
                    "source_file_id": fid,
                    "tvdb_id": tvdb_id,
                    "season_number": season_num,
                    "episode_numbers": ep_nums,
                    "episode_title": ep_title,
                    "episode_overview": ep_overview,
                    "air_date": air_date,
                    "runtime_min": ep_runtime,
                    "source_path": f.get("path") or "",
                    "source_rel_path": f.get("relativePath") or "",
                    "source_size": f.get("size") or 0,
                    "source_quality": _quality_name(f),
                    "source_scene_name": f.get("sceneName") or "",
                    "source_release_group": f.get("releaseGroup") or "",
                    "source_date_added": f.get("dateAdded") or "",
                }

                if existing_ep is None:
                    adopted = None
                    if legacy and ep_nums:
                        adopted = legacy["episode_files"].get((tvdb_id, season_num, ep_nums[0]))
                    if not adopted:
                        adopted = migrate.scan_existing_episode_file(root, show_folder, season_num, ep_nums)
                    if adopted:
                        ep_payload.update({
                            "status": "completed",
                            "output_path": adopted["output_path"],
                            "output_size": adopted["output_size"],
                            "output_speed": adopted["output_speed"],
                            "abridged_source_file_id": fid,
                        })
                    else:
                        ep_payload["status"] = "idle"

                ep = self.db.upsert_episode_file(ep_payload)

                if ep["status"] == "completed" and ep.get("output_path") and not Path(ep["output_path"]).is_file():
                    ep = self.db.update_episode_file(fid, status="idle", output_path="", output_size=0)

                if ep["effective_speed"] in OUTPUT_SPEEDS and series_obj["auto_abridge"]:
                    if ep["status"] == "idle":
                        if ep["effective_speed"] == "original":
                            self.link_original_episode(fid)
                        else:
                            self.queue_episode(fid)

            removed_eps = self.db.mark_missing_episodes(tvdb_id, present_fids)
            for r in removed_eps:
                ep_row = self.db.get_episode_file(r["source_file_id"]) or r
                if settings.get("delete_on_source_removed") or (ep_row.get("output_speed") or "").lower() == "original":
                    _cleanup_abridged_file(r.get("output_path"), root)
                    self.db.update_episode_file(r["source_file_id"], output_path="", output_size=0, output_speed="", status="skipped")

        self.db.mark_missing_series(present_tvdb)
