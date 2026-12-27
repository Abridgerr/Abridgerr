"""
worker.py -- Single-concurrency abridge.py job runner backed by SQLite,
with live Server-Sent Events (SSE) progress/log broadcasting, direct atomic
placement into the abridged library root, and optional Plex/Jellyfin refresh.
"""
import asyncio
from collections import deque
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

from abridge_core.analyze import analyze_media
from abridge_core.studio import extract_studio_card
from db import ENCODE_SPEEDS, OUTPUT_SPEEDS
from plex import read_abridged_watch_cursor, refresh_and_apply_plex_cursor

_PRE_SEGMENTS = 5.0
_SEGMENTS_END = 90.0
CANCEL_KILL_TIMEOUT = 10
LIVE_LOG_BUFFER = 500
SAVED_LOG_TAIL = 200

_PHASE_PROGRESS = {
    "probing": 1.0,
    "counting_subs": 2.0,
    "extracting_subs": 3.0,
    "ocring_subs": 4.0,
    "encoding": 5.0,
    "fitting_audio": 90.5,
    "remapping_subs": 96.0,
    "concatenating": 96.5,
    "muxing": 97.5,
}


def log(msg):
    print(f"[worker] {msg}", flush=True)


def _kill_process_group(proc, timeout=CANCEL_KILL_TIMEOUT):
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


class EventBroadcaster:
    """Thread-safe fan-out broadcaster delivering real-time SSE events from
    worker/sync threads to any number of connected async FastAPI clients."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers = []  # list of (loop, asyncio.Queue)

    def subscribe(self, loop):
        q = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers.append((loop, q))
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers = [(l, sq) for (l, sq) in self._subscribers if sq is not q]

    def publish(self, event, data):
        payload = {"event": event, "data": data, "ts": time.time()}
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(_put_drop_oldest, q, payload)
            except RuntimeError:
                pass


def _put_drop_oldest(q, item):
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        pass


def _notify_jellyfin(settings):
    """Best-effort Jellyfin library refresh on job completion."""
    jf_url = (settings.get("jellyfin_url") or "").strip().rstrip("/")
    jf_key = (settings.get("jellyfin_api_key") or "").strip()
    if jf_url and jf_key:
        try:
            req = urllib.request.Request(
                f"{jf_url}/Library/Refresh",
                method="POST",
                headers={"X-Emby-Token": jf_key},
            )
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as e:
            log(f"Jellyfin refresh skipped/failed: {e}")


class EncodeWorker:
    def __init__(self, db, scratch_dir, root_folders, broadcaster, abridge_script="/app/abridge.py", on_movie_analyzed=None, studio_cards_dir=None):
        self.db = db
        self.scratch_dir = Path(scratch_dir)
        self.root_folders = root_folders
        self.broadcaster = broadcaster
        self.abridge_script = str(abridge_script)
        self.on_movie_analyzed = on_movie_analyzed
        self.studio_cards_dir = Path(studio_cards_dir) if studio_cards_dir else None
        self.wakeup = threading.Event()
        self.stopping = threading.Event()
        self._lock = threading.Lock()
        self._proc = None
        self._running_job = None
        self._cancelled_ids = set()
        self._live_logs = deque(maxlen=LIVE_LOG_BUFFER)
        self._live_job_id = None

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self.stopping.set()
        self.wakeup.set()
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            log("Stopping active encode for shutdown...")
            _kill_process_group(proc)

    def get_live_logs(self, job_id):
        with self._lock:
            if self._live_job_id == job_id:
                return list(self._live_logs)
        job = self.db.get_job(job_id)
        if job and job.get("log_tail"):
            return job["log_tail"].splitlines()
        return []

    def cancel_job(self, job_id):
        job = self.db.get_job(job_id)
        if not job:
            return False
        if job["status"] == "queued":
            self.db.update_job(job_id, status="cancelled", finished_at=time.time())
            if job.get("job_type", "encode") == "encode":
                self._reset_media_status_after_cancel(job)
            self.broadcaster.publish("jobs_updated", {})
            return True
        if job["status"] == "encoding":
            proc = None
            with self._lock:
                self._cancelled_ids.add(job_id)
                if self._running_job and self._running_job["id"] == job_id:
                    proc = self._proc
            if proc is not None:
                threading.Thread(target=_kill_process_group, args=(proc,), daemon=True).start()
            return True
        return False

    def get_running_job(self):
        with self._lock:
            return dict(self._running_job) if self._running_job else None

    def cancel_if_running(self, media_type, media_key, job_type="encode"):
        with self._lock:
            rj = self._running_job
        if (
            rj
            and rj["media_type"] == media_type
            and str(rj["media_key"]) == str(media_key)
            and (job_type is None or rj.get("job_type", "encode") == job_type)
        ):
            return self.cancel_job(rj["id"])
        return False

    def _reset_media_status_after_cancel(self, job):
        has_replacement = self.db.has_queued_job(job["media_type"], job["media_key"], job_type="encode")
        if job["media_type"] == "movie":
            m = self.db.get_movie(int(job["media_key"]))
            if m:
                new_st = "queued" if has_replacement else (
                    "completed" if (m.get("output_path") and Path(m["output_path"]).is_file()) else (
                        "skipped" if m["speed"] == "off" else "idle"
                    )
                )
                self.db.update_movie(int(job["media_key"]), status=new_st)
        elif job["media_type"] == "episode":
            ep = self.db.get_episode_file(int(job["media_key"]))
            if ep:
                new_st = "queued" if has_replacement else (
                    "completed" if (ep.get("output_path") and Path(ep["output_path"]).is_file()) else (
                        "skipped" if ep["effective_speed"] == "off" else "idle"
                    )
                )
                self.db.update_episode_file(int(job["media_key"]), status=new_st)

    def _loop(self):
        while not self.stopping.is_set():
            job = self._pick_next_job()
            if job is None:
                self.wakeup.wait(timeout=15)
                self.wakeup.clear()
                continue
            try:
                self._run_job(job)
            except Exception as e:
                log(f"[!] Worker error on job #{job['id']} ({job['title']}): {e!r}")
                with self._lock:
                    proc, self._proc, self._running_job = self._proc, None, None
                if proc is not None and proc.poll() is None:
                    _kill_process_group(proc)
                self._fail_job(job, f"abridgerr error: {e}", [])
                self.stopping.wait(5)

    def _pick_next_job(self):
        job = self.db.next_queued_job()
        if job is None:
            return None
        if job.get("job_type") == "analyze":
            return job
        settings = self.db.get_settings()
        min_free = float(settings.get("min_free_gb") or 0)
        if min_free > 0:
            self.scratch_dir.mkdir(parents=True, exist_ok=True)
            check_dirs = [self.scratch_dir]
            target_kind = "radarr" if job["media_type"] == "movie" else "sonarr"
            target_root = self.root_folders.get(target_kind)
            if target_root is not None:
                target_root = Path(target_root)
                target_root.mkdir(parents=True, exist_ok=True)
                if target_root != self.scratch_dir:
                    check_dirs.append(target_root)
            for d in check_dirs:
                free_gb = shutil.disk_usage(d).free / (1024 ** 3)
                if free_gb < min_free:
                    log(f"[!] Only {free_gb:.1f} GB free on {d} (min_free_gb={min_free}) -- holding queue.")
                    return None
        return job

    def _read_events(self, events_path, offset):
        parsed = []
        if not events_path.exists():
            return parsed, offset
        try:
            with events_path.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(offset)
                for raw in f:
                    if not raw.endswith("\n"):
                        break
                    offset += len(raw.encode("utf-8"))
                    try:
                        parsed.append(json.loads(raw))
                    except json.JSONDecodeError:
                        pass
        except OSError:
            pass
        return parsed, offset

    def _run_job(self, job):
        if job.get("job_type") == "analyze":
            self._run_analyze_job(job)
            return
        job_id = job["id"]
        settings = self.db.get_settings()
        work_dir = self.scratch_dir / ".abridgerr-work" / f"job_{job_id}"
        shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        scratch_dir = work_dir / "_tmp"
        events_path = work_dir / "events.jsonl"

        started = time.time()
        self.db.update_job(job_id, status="encoding", phase="probing", percentage=0.0, started_at=started)
        if job["media_type"] == "movie":
            self.db.update_movie(int(job["media_key"]), status="encoding", last_error="")
        else:
            self.db.update_episode_file(int(job["media_key"]), status="encoding", last_error="")

        quality_str = str(max(1, min(51, int(settings.get("video_quality") or 20))))
        cmd = [
            sys.executable, "-u", self.abridge_script,
            job["source_path"], str(work_dir),
            "--speed", job["speed"],
            "--lang", job["lang"],
            "--encoder", str(settings.get("encoder", "auto")),
            "--video-codec", str(settings.get("video_codec", "hevc")),
            "--crf", quality_str,
            "--qsv-quality", quality_str,
            "--vaapi-qp", quality_str,
            "--nvenc-cq", quality_str,
            "--temp-dir", str(scratch_dir),
            "--events-file", str(events_path),
        ]
        if job.get("embed_subs"):
            cmd.append("--embed-subs")
        if job.get("burn_subs"):
            cmd.append("--burn-subs")
        if not job.get("cross_lang", True):
            cmd.append("--no-cross-lang-dialog-detection")
        if job.get("audio_track") is not None:
            cmd += ["--audio-track", str(job["audio_track"])]
        if job.get("sub_track") is not None:
            cmd += ["--sub-track", str(job["sub_track"])]
        cmd += list(job.get("extra_args") or [])

        with self._lock:
            if job_id in self._cancelled_ids or self.stopping.is_set():
                shutil.rmtree(work_dir, ignore_errors=True)
                self._cancelled_ids.discard(job_id)
                return
            self._live_job_id = job_id
            self._live_logs.clear()
            self._running_job = job
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", bufsize=1, start_new_session=True,
            )
            proc = self._proc

        log(f"Started job #{job_id}: {job['title']} [{job['speed']}, lang={job['lang']}]")
        self.broadcaster.publish("jobs_updated", {"job_id": job_id})

        lines = []
        percentage = 0.0
        phase = "probing"
        segments_done = 0
        segments_total = 0
        segments_started = None
        events_offset = 0
        completed_ev = None
        failed_ev = None
        last_push = 0.0

        def _push_progress(force=False):
            nonlocal last_push
            now = time.time()
            if not force and now - last_push < 0.25:
                return
            last_push = now
            eta = None
            if segments_started is not None and percentage > _PRE_SEGMENTS and percentage < 100.0:
                eta = (now - segments_started) * (100.0 - percentage) / (percentage - _PRE_SEGMENTS)
            self.db.update_job(
                job_id, phase=phase, percentage=round(percentage, 1),
                segments_done=segments_done, segments_total=segments_total, eta_seconds=eta,
            )
            self.broadcaster.publish("job_progress", {
                "job_id": job_id,
                "phase": phase,
                "percentage": round(percentage, 1),
                "segments_done": segments_done,
                "segments_total": segments_total,
                "eta_seconds": eta,
            })

        drain_lock = threading.Lock()
        drain_stop = threading.Event()

        def _drain():
            nonlocal events_offset, phase, percentage, segments_done, segments_total
            nonlocal segments_started, completed_ev, failed_ev
            with drain_lock:
                evts, events_offset = self._read_events(events_path, events_offset)
                if not evts:
                    return
                dirty = False
                force_push = False
                for ev in evts:
                    et = ev.get("event")
                    if et == "phase":
                        phase = ev.get("phase") or phase
                        pct = _PHASE_PROGRESS.get(phase)
                        if pct is not None and pct > percentage:
                            percentage = pct
                        dirty = True
                        force_push = True
                    elif et == "segments_built":
                        segments_total = int(ev.get("total") or 0)
                        phase = "encoding"
                        if segments_started is None:
                            segments_started = time.time()
                        dirty = True
                        force_push = True
                    elif et == "segment_done":
                        new_done = int(ev.get("completed") or 0)
                        frames_done = ev.get("frames_done")
                        frames_total = ev.get("frames_total")
                        if segments_started is None or new_done < segments_done:
                            segments_started = time.time()
                        segments_done = new_done
                        segments_total = max(int(ev.get("total") or 1), 1)
                        phase = "encoding"
                        if frames_done is not None and frames_total:
                            frac = min(1.0, max(0.0, float(frames_done) / max(1.0, float(frames_total))))
                        else:
                            frac = min(1.0, max(0.0, segments_done / segments_total))
                        percentage = _PRE_SEGMENTS + (_SEGMENTS_END - _PRE_SEGMENTS) * frac
                        dirty = True
                    elif et == "completed":
                        completed_ev = ev
                    elif et == "failed":
                        failed_ev = ev
                if dirty:
                    _push_progress(force=force_push)

        def _drain_poller():
            while not drain_stop.wait(1.0):
                _drain()

        poller = threading.Thread(target=_drain_poller, daemon=True)
        poller.start()
        try:
            for line in proc.stdout:
                stripped = line.rstrip("\n")
                lines.append(stripped)
                with self._lock:
                    self._live_logs.append(stripped)
                self.broadcaster.publish("job_log", {"job_id": job_id, "line": stripped})
                _drain()
        finally:
            drain_stop.set()
            poller.join(timeout=2)
            if proc.stdout:
                proc.stdout.close()

        returncode = proc.wait()
        _drain()

        with self._lock:
            self._proc = None
            self._running_job = None
            was_cancelled = job_id in self._cancelled_ids
            self._cancelled_ids.discard(job_id)

        if self.stopping.is_set():
            shutil.rmtree(work_dir, ignore_errors=True)
            self.db.update_job(job_id, status="queued", phase="queued", percentage=0.0, started_at=None, eta_seconds=None)
            return

        if was_cancelled:
            shutil.rmtree(work_dir, ignore_errors=True)
            self.db.update_job(
                job_id, status="cancelled", finished_at=time.time(),
                log_tail="\n".join(lines[-SAVED_LOG_TAIL:]),
            )
            self._reset_media_status_after_cancel(job)
            self.broadcaster.publish("jobs_updated", {"job_id": job_id})
            self.broadcaster.publish("library_updated", {})
            return

        # Locate output file
        out_file = None
        if completed_ev and completed_ev.get("output_path"):
            cand = Path(completed_ev["output_path"])
            if cand.is_file():
                out_file = cand
        if out_file is None:
            cands = [p for p in work_dir.iterdir()
                     if p.is_file() and not p.name.startswith(".")
                     and (".ABRIDGED." in p.name or ".ABRIDGED-" in p.name or "-ABRIDGED" in p.name)]
            if len(cands) == 1:
                out_file = cands[0]

        if returncode == 0 and out_file is not None:
            from sync import (
                cleanup_hidden_episode_versions,
                cleanup_hidden_movie_versions,
                compute_remapped_cursor_ms,
                hidden_cached_path,
                unlink_original_with_sidecars,
            )

            target = Path(job["target_path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            target_kind = "radarr" if job["media_type"] == "movie" else "sonarr"
            root_folder = self.root_folders.get(target_kind)

            # Inspect existing DB item & capture live Plex watch cursor BEFORE swapping files
            m = None
            ep = None
            series = None
            old_output = None
            old_speed = ""
            old_cursor = None
            if job["media_type"] == "movie":
                m = self.db.get_movie(int(job["media_key"]))
                if m:
                    old_speed = (m.get("output_speed") or "").lower()
                    if m.get("output_path") and m["output_path"] != str(target):
                        old_output = m["output_path"]
                    if old_speed in OUTPUT_SPEEDS and old_speed != job["speed"] and m.get("output_path"):
                        old_cursor = read_abridged_watch_cursor(
                            settings, "movie", root_folder, m["output_path"], tmdb_id=int(job["media_key"])
                        )
            else:
                ep = self.db.get_episode_file(int(job["media_key"]))
                if ep:
                    series = self.db.get_series_detail(ep["tvdb_id"])
                    old_speed = (ep.get("output_speed") or "").lower()
                    if ep.get("output_path") and ep["output_path"] != str(target):
                        old_output = ep["output_path"]
                    ep_num = ep["episode_numbers"][0] if ep.get("episode_numbers") else None
                    if old_speed in OUTPUT_SPEEDS and old_speed != job["speed"] and ep.get("output_path"):
                        old_cursor = read_abridged_watch_cursor(
                            settings, "episode", root_folder, ep["output_path"],
                            tvdb_id=ep["tvdb_id"],
                            show_folder=(series.get("source_folder") if series else None),
                            season=ep.get("season_number"),
                            episode=ep_num,
                        )

            # Write/move into a unique staging dotfile on the destination filesystem first,
            # then atomically replace so Plex/Jellyfin never scan partial copies and we
            # never collide with a hidden cached speed dotfile.
            tmp_target = target.parent / f".{target.name}.abridgerr-tmp"
            try:
                shutil.move(str(out_file), str(tmp_target))
                os.replace(str(tmp_target), str(target))
            except Exception:
                tmp_target.unlink(missing_ok=True)
                raise
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

            out_size = target.stat().st_size
            runtimes = (completed_ev or {}).get("runtimes")
            timeline = (completed_ev or {}).get("timeline")
            dialog_pct = (completed_ev or {}).get("dialog_pct")
            final_dur_sec = (completed_ev or {}).get("final_duration_sec")
            abridged_min = round(final_dur_sec / 60.0, 2) if final_dur_sec else None
            encoder_used = (completed_ev or {}).get("encoder_used") or str(settings.get("encoder", "auto"))
            summary = (completed_ev or {}).get("summary") or ""
            ev_segments = (completed_ev or {}).get("segments")
            ev_speeds = (completed_ev or {}).get("speeds")

            # Compute exact remapped Plex cursor if switching speeds mid-watch
            new_offset_ms = None
            if old_cursor:
                item_timeline = timeline or (m.get("timeline") if m else (ep.get("timeline") if ep else []))
                item_dur_sec = float((m.get("runtime_min") if m else (ep.get("runtime_min") if ep else 0)) or 0) * 60.0
                new_offset_ms = compute_remapped_cursor_ms(
                    old_cursor["view_offset_ms"],
                    old_speed,
                    job["speed"],
                    db=self.db,
                    source_path=job["source_path"],
                    timeline_bins=item_timeline,
                    duration_sec=item_dur_sec,
                    segments=ev_segments,
                    speeds=ev_speeds,
                )

            purge_cache = bool(job.get("purge_cache"))
            if job["media_type"] == "movie":
                self.db.update_movie(
                    int(job["media_key"]),
                    status="completed",
                    output_path=str(target),
                    output_size=out_size,
                    output_speed=job["speed"],
                    abridged_source_file_id=m["source_file_id"] if m else None,
                    abridged_runtime_min=abridged_min,
                    dialog_pct=dialog_pct,
                    runtimes=runtimes,
                    timeline=timeline if timeline else (m.get("timeline") if m else []),
                    last_error="",
                )
            else:
                self.db.update_episode_file(
                    int(job["media_key"]),
                    status="completed",
                    output_path=str(target),
                    output_size=out_size,
                    output_speed=job["speed"],
                    abridged_source_file_id=ep["source_file_id"] if ep else None,
                    abridged_runtime_min=abridged_min,
                    dialog_pct=dialog_pct,
                    runtimes=runtimes,
                    timeline=timeline if timeline else (ep.get("timeline") if ep else []),
                    last_error="",
                )

            # Either purge all cached/old files (Re-abridge / source upgrade / track override),
            # unlink an old Original hardlink (never dotfile-hide hardlinks), or hide the
            # previous encoded speed as a dotfile for instant switch-back.
            if purge_cache:
                if job["media_type"] == "movie" and m:
                    cleanup_hidden_movie_versions(root_folder, m)
                elif ep and series:
                    cleanup_hidden_episode_versions(root_folder, series, ep)
                if old_output:
                    unlink_original_with_sidecars(old_output)
            elif old_output and (Path(old_output).is_file() or Path(old_output).is_symlink()):
                if old_speed == "original":
                    unlink_original_with_sidecars(old_output)
                else:
                    try:
                        os.replace(old_output, str(hidden_cached_path(old_output)))
                    except OSError:
                        try:
                            Path(old_output).unlink(missing_ok=True)
                        except OSError:
                            pass

            self.db.update_job(
                job_id,
                status="completed",
                phase="completed",
                percentage=100.0,
                eta_seconds=0.0,
                output_size=out_size,
                encoder_used=encoder_used,
                summary=summary,
                runtimes=runtimes,
                log_tail="\n".join(lines[-SAVED_LOG_TAIL:]),
                finished_at=time.time(),
            )
            log(f"Completed job #{job_id}: {job['title']} -> {target}")
            _notify_jellyfin(settings)
            if (settings.get("plex_url") or "").strip() and (settings.get("plex_token") or "").strip():
                ep_num = ep["episode_numbers"][0] if (ep and ep.get("episode_numbers")) else None
                threading.Thread(
                    target=refresh_and_apply_plex_cursor,
                    kwargs=dict(
                        settings=settings,
                        media_type=job["media_type"],
                        root_folder=root_folder,
                        target_path=str(target),
                        old_cursor=old_cursor,
                        new_offset_ms=new_offset_ms,
                        old_speed=old_speed,
                        new_speed=job["speed"],
                        tmdb_id=int(job["media_key"]) if job["media_type"] == "movie" else None,
                        tvdb_id=ep["tvdb_id"] if ep else None,
                        show_folder=(series.get("source_folder") if series else None),
                        season=ep.get("season_number") if ep else None,
                        episode=ep_num,
                        title=job["title"],
                    ),
                    daemon=True,
                ).start()
            self.broadcaster.publish("jobs_updated", {"job_id": job_id})
            self.broadcaster.publish("library_updated", {})
            return

        shutil.rmtree(work_dir, ignore_errors=True)
        reason = (failed_ev or {}).get("error")
        if not reason:
            errs = [l.strip() for l in lines if l.lstrip().startswith("[!]")]
            errs = [e for e in errs if e.startswith("[!] Failed to process")] or errs
            plain = [l.strip() for l in lines if l.strip()]
            reason = (
                errs[-1].removeprefix("[!]").strip()
                if errs
                else f"abridge.py exited with code {returncode}" + (f": {plain[-1]}" if plain else "")
            )
        self._fail_job(job, reason, lines)

    def _run_analyze_job(self, job):
        job_id = job["id"]
        started = time.time()
        lines = []
        with self._lock:
            if job_id in self._cancelled_ids or self.stopping.is_set():
                self._cancelled_ids.discard(job_id)
                return
            self._live_job_id = job_id
            self._live_logs.clear()
            self._running_job = job
            self._proc = None

        self.db.update_job(job_id, status="encoding", phase="probing", percentage=5.0, started_at=started)
        log(f"Started analyze job #{job_id}: {job['title']}")
        self.broadcaster.publish("jobs_updated", {"job_id": job_id})

        def _emit(phase, pct, msg):
            if msg:
                lines.append(msg)
                with self._lock:
                    self._live_logs.append(msg)
                self.broadcaster.publish("job_log", {"job_id": job_id, "line": msg})
            self.db.update_job(job_id, phase=phase, percentage=round(float(pct), 1))
            self.broadcaster.publish("job_progress", {
                "job_id": job_id,
                "phase": phase,
                "percentage": round(float(pct), 1),
                "segments_done": 0,
                "segments_total": 0,
                "eta_seconds": None,
            })

        try:
            src_path = Path(job["source_path"])
            if not src_path.is_file():
                raise FileNotFoundError(f"Source file not found on disk: {src_path}")
            st = src_path.stat()
            result = analyze_media(
                str(src_path),
                lang=job.get("lang") or None,
                sub_track=job.get("sub_track"),
                audio_track=job.get("audio_track"),
                cross_lang=job.get("cross_lang", True),
                progress_cb=_emit,
            )
            with self._lock:
                was_cancelled = job_id in self._cancelled_ids
                self._cancelled_ids.discard(job_id)
                self._running_job = None
            if self.stopping.is_set():
                self.db.update_job(job_id, status="queued", phase="queued", percentage=0.0, started_at=None)
                return
            if was_cancelled:
                self.db.update_job(
                    job_id, status="cancelled", finished_at=time.time(),
                    log_tail="\n".join(lines[-SAVED_LOG_TAIL:]),
                )
                self.broadcaster.publish("jobs_updated", {"job_id": job_id})
                return

            if job.get("sub_track") is None and job.get("audio_track") is None:
                self.db.set_probe_cache(str(src_path), st.st_mtime, st.st_size, result)

            updates = {}
            if result.get("runtimes") and result["runtimes"].get("heavy") is not None:
                updates["runtimes"] = result["runtimes"]
            if result.get("timeline"):
                updates["timeline"] = result["timeline"]
            if result.get("dialog_pct") is not None:
                updates["dialog_pct"] = result["dialog_pct"]
            if job["media_type"] == "movie" and self.studio_cards_dir is not None:
                try:
                    tid = int(job["media_key"])
                    card_path = self.studio_cards_dir / f"{tid}.jpg"
                    movie_row = self.db.get_movie(tid)
                    if not card_path.is_file() or (movie_row and movie_row.get("studio_card_ts") is None):
                        _emit("capturing_studio", 95.0, "Capturing opening studio logo card...")
                        ts = extract_studio_card(str(src_path), str(card_path))
                        if ts is not None:
                            updates["studio_card_ts"] = ts
                except Exception as e:
                    log(f"Studio card capture skipped for {job['title']}: {e}")
            if updates:
                if job["media_type"] == "movie":
                    self.db.update_movie(int(job["media_key"]), **updates)
                else:
                    self.db.update_episode_file(int(job["media_key"]), **updates)

            act = result.get("activity") or {}
            summary_parts = []
            if result.get("dialog_pct") is not None:
                summary_parts.append(f"Dialog {result['dialog_pct']}%")
            elif result.get("needs_ocr"):
                summary_parts.append("PGS subs")
            if act.get("gap_busy_min") is not None and act.get("gap_busy_pct") is not None:
                summary_parts.append(f"Busy gaps {act['gap_busy_min']}m ({act['gap_busy_pct']}%)")
            elif act.get("combined"):
                summary_parts.append("Activity profile ready")
            summary = " · ".join(summary_parts) or (result.get("note") or "Analyzed")

            self.db.update_job(
                job_id,
                status="completed",
                phase="completed",
                percentage=100.0,
                eta_seconds=0.0,
                summary=summary,
                runtimes=result.get("runtimes"),
                log_tail="\n".join(lines[-SAVED_LOG_TAIL:]),
                finished_at=time.time(),
            )
            log(f"Completed analyze job #{job_id}: {job['title']} ({summary})")
            if job["media_type"] == "movie" and self.on_movie_analyzed:
                self.on_movie_analyzed(int(job["media_key"]))
            self.broadcaster.publish("jobs_updated", {"job_id": job_id})
            self.broadcaster.publish("library_updated", {})
        except Exception as e:
            with self._lock:
                self._running_job = None
                self._cancelled_ids.discard(job_id)
            self._fail_job(job, str(e), lines)

    def _fail_job(self, job, reason, lines):
        job_id = job["id"]
        self.db.update_job(
            job_id,
            status="failed",
            phase="failed",
            error=reason,
            log_tail="\n".join(lines[-SAVED_LOG_TAIL:]),
            finished_at=time.time(),
        )
        if job.get("job_type", "encode") == "encode":
            if job["media_type"] == "movie":
                self.db.update_movie(int(job["media_key"]), status="failed", last_error=reason)
            else:
                self.db.update_episode_file(int(job["media_key"]), status="failed", last_error=reason)
        log(f"[!] Failed job #{job_id} ({job['title']}): {reason}")
        self.broadcaster.publish("jobs_updated", {"job_id": job_id})
        self.broadcaster.publish("library_updated", {})
