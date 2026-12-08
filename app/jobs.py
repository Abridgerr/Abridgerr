"""
jobs.py -- the download client's actual job queue: one abridge.py run per
job, strictly one at a time (concurrent encodes would just contend for the
same GPU/CPU), persisted to /config/jobs.json so Radarr/Sonarr's view of
the queue/history survives a restart.

A job's lifecycle mirrors SABnzbd's own vocabulary, since that's what
server.py reports it as: Queued -> Downloading (abridge.py running) ->
Completed | Failed. A job interrupted by a restart goes back to Queued and
starts over.
"""
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

_SEGMENT_RE = re.compile(r"segment \d+/\d+ done \((\d+)/(\d+) complete\)")
_BUILT_RE = re.compile(r"Built \d+ segment\(s\)")

# Rough share of the total run each phase takes -- everything before the
# first segment (probing, subtitle extraction/OCR) and everything after the
# last (concat, subtitle remap/mux) is short next to the segment encodes.
_PRE_SEGMENTS = 5.0
_SEGMENTS_END = 90.0
FAILURE_TAIL_LINES = 30

_PHASE_MARKERS = [
    # Before the segments: on a big source (a Blu-ray remux) the full-file
    # reads and the OCR take minutes, so each step moves progress a little.
    ("Probing duration", 1.0),
    ("Counting subtitle lines", 2.0),
    ("Extracting bitmap subtitle track", 3.0),
    ("OCRing bitmap subtitle track", 4.0),
    ("Extracting embedded subtitle track", 4.0),
    # The remap now comes just before the concat, which also muxes the
    # subtitles; "Muxing" is still light mode's separate subtitle pass.
    ("Remapping subtitle timestamps", 91.0),
    ("Concatenating segments", 92.0),
    ("Muxing", 97.0),
]


def log(msg):
    print(f"[jobs] {msg}", flush=True)


class JobStore:
    def __init__(self, state_path, downloads_dir, arr_logs, min_free_gb, encoder, video_codec):
        self.state_path = Path(state_path)
        self.downloads_dir = Path(downloads_dir)
        self.arr_logs = arr_logs  # kind -> arrlog.ArrLog
        self.min_free_gb = min_free_gb
        self.encoder = encoder
        self.video_codec = video_codec
        self.lock = threading.Lock()
        self.wakeup = threading.Event()
        self.jobs = []
        self.proc = None
        self.running_id = None
        self._load()

    # --- persistence -------------------------------------------------------

    def _load(self):
        if self.state_path.exists():
            try:
                self.jobs = json.loads(self.state_path.read_text())
            except json.JSONDecodeError as e:
                log(f"[!] Couldn't parse {self.state_path} ({e}) -- starting with an empty queue.")
        for job in self.jobs:
            if job["status"] == "Downloading":
                job.update(status="Queued", percentage=0.0, started=None)
                log(f"Re-queued {job['name']!r}, interrupted by a restart.")
        self._save()

    def _save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.jobs, indent=2))
        tmp.replace(self.state_path)

    # --- queries (all return copies, safe to read outside the lock) --------

    def list(self, kind, statuses):
        with self.lock:
            return [dict(j) for j in self.jobs if j["kind"] == kind and j["status"] in statuses]

    # --- mutations (driven by the SABnzbd API) -----------------------------

    def add(self, kind, category, name, meta):
        job = {
            "nzo_id": f"SABnzbd_nzo_{secrets.token_hex(6)}",
            "kind": kind,
            "category": category,
            "name": name,
            "status": "Queued",
            "percentage": 0.0,
            "size_bytes": meta.get("size_bytes", 0),
            "source_path": meta["source_path"],
            "speed": meta["speed"],
            "lang": meta["lang"],
            "extra_args": meta.get("extra_args", []),
            "added": time.time(),
            "started": None,
            "finished": None,
            "eta_seconds": None,
            "fail_message": "",
            "storage": "",
        }
        with self.lock:
            self.jobs.append(job)
            self._save()
        log(f"Queued {name!r} ({job['nzo_id']}): {meta['source_path']} "
            f"[speed={meta['speed']}, lang={meta['lang']}]")
        self.arr_logs[kind].info(f"Queued {name} (speed {meta['speed']}, language {meta['lang']}) "
                                 f"from {meta['source_path']}")
        self.wakeup.set()
        return job["nzo_id"]

    def delete(self, nzo_id, del_files):
        with self.lock:
            job = next((j for j in self.jobs if j["nzo_id"] == nzo_id), None)
            if job is None:
                return False
            self.jobs.remove(job)
            self._save()
            if self.running_id == nzo_id and self.proc is not None:
                log(f"Cancelling running job {job['name']!r}.")
                self.arr_logs[job["kind"]].info(f"Cancelled {job['name']} while abridging")
                try:
                    os.killpg(self.proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        if del_files and job.get("storage"):
            shutil.rmtree(job["storage"], ignore_errors=True)
        log(f"Removed {job['name']!r} ({nzo_id}){' and its files' if del_files else ''}.")
        return True

    def retry(self, nzo_id):
        with self.lock:
            job = next((j for j in self.jobs if j["nzo_id"] == nzo_id and j["status"] == "Failed"), None)
            if job is None:
                return False
            job.update(status="Queued", percentage=0.0, fail_message="", started=None, finished=None)
            self._save()
        self.wakeup.set()
        return True

    # --- worker ------------------------------------------------------------

    def run_forever(self):
        while True:
            job = self._next_job()
            if job is None:
                self.wakeup.wait(timeout=30)
                self.wakeup.clear()
                continue
            try:
                self._run(job)
            except Exception as e:
                # Anything _run didn't expect (the work folder can't be
                # created, the disk is full when the result is moved, ...).
                # Uncaught, it ended this thread: the job stayed "Downloading"
                # and nothing queued after it ran until the next restart.
                log(f"[!] Job {job['name']!r} crashed: {e!r}")
                with self.lock:
                    proc, self.proc, self.running_id = self.proc, None, None
                if proc is not None and proc.poll() is None:
                    try:  # don't leave its encode running next to the next job's
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                try:
                    if self._update(job["nzo_id"], save=True, status="Failed", finished=time.time(),
                                    fail_message=f"abridgerr error: {e!r}"):
                        self.arr_logs[job["kind"]].error(f"Failed to abridge {job['name']}: abridgerr error: {e!r}")
                except Exception as e2:
                    log(f"[!] Couldn't record that failure: {e2!r}")
                time.sleep(5)  # whatever broke it may still be broken for the next job

    def _next_job(self):
        with self.lock:
            queued = sorted((j for j in self.jobs if j["status"] == "Queued"), key=lambda j: j["added"])
        if not queued:
            return None
        if self.min_free_gb > 0:
            free_gb = shutil.disk_usage(self.downloads_dir).free / 1024 ** 3
            if free_gb < self.min_free_gb:
                log(f"[!] Only {free_gb:.1f}GB free at {self.downloads_dir} (min_free_gb={self.min_free_gb}) "
                    f"-- holding {len(queued)} queued job(s).")
                return None
        return queued[0]

    def _update(self, nzo_id, save=False, **fields):
        with self.lock:
            job = next((j for j in self.jobs if j["nzo_id"] == nzo_id), None)
            if job is None:
                return False  # deleted from Radarr/Sonarr while running
            job.update(fields)
            if save:
                self._save()
            return True

    def _run(self, job):
        nzo_id = job["nzo_id"]
        work_dir = self.downloads_dir / job["category"] / ".incomplete" / nzo_id
        shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True)
        arr_log = self.arr_logs[job["kind"]]
        started = time.time()
        self._update(nzo_id, save=True, status="Downloading", started=started, percentage=0.0)

        cmd = ([sys.executable, "-u", "/app/abridge.py", job["source_path"], str(work_dir),
                "--speed", job["speed"], "--lang", job["lang"], "--embed-subs",
                "--encoder", self.encoder, "--video-codec", self.video_codec]
               + job["extra_args"])
        log(f"Starting {job['name']!r}: {' '.join(cmd)}")
        arr_log.info(f"Abridging {job['name']}")
        arr_log.debug(f"Running: {' '.join(cmd)}")
        lines = []
        # Own session so a cancel can take down abridge.py AND its ffmpeg
        # children in one killpg.
        with self.lock:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, errors="replace", bufsize=1, start_new_session=True)
            self.running_id = nzo_id
        percentage = 0.0
        segments_started = None
        for line in self.proc.stdout:
            print(line, end="", flush=True)
            lines.append(line)
            if line.strip():
                arr_log.debug(line, component="abridge.py")
            if segments_started is None and _BUILT_RE.match(line):
                segments_started = time.time()
            new_pct = _progress_from_line(line)
            if new_pct is not None and new_pct > percentage:
                percentage = new_pct
                # No time left until segments are being encoded: the steps
                # before them say nothing about how long those will take.
                # From then on it's extrapolated from the segments' own pace.
                eta = None
                if segments_started is not None and percentage > _PRE_SEGMENTS:
                    if percentage < 100.0:
                        eta = (time.time() - segments_started) * (100.0 - percentage) / (percentage - _PRE_SEGMENTS)
                self._update(nzo_id, percentage=percentage, eta_seconds=eta)
        returncode = self.proc.wait()
        with self.lock:
            self.proc = None
            self.running_id = None

        elapsed = time.time() - started

        outputs = [p for p in work_dir.iterdir() if p.is_file() and "-ABRIDGED" in p.name]
        if returncode == 0 and len(outputs) == 1:
            final_dir = self.downloads_dir / job["category"] / job["name"]
            shutil.rmtree(final_dir, ignore_errors=True)
            final_dir.mkdir(parents=True)
            final_path = final_dir / f"{job['name']}{outputs[0].suffix}"
            shutil.move(str(outputs[0]), final_path)
            shutil.rmtree(work_dir, ignore_errors=True)
            if self._update(nzo_id, save=True, status="Completed", percentage=100.0, finished=time.time(),
                            storage=str(final_dir), size_bytes=final_path.stat().st_size):
                log(f"Completed {job['name']!r} in {elapsed / 60:.1f} min -> {final_path}")
                summary = "".join(lines).partition("=== Summary ===")[2].strip()
                arr_log.info(f"Abridged {job['name']} in {elapsed / 60:.1f} min"
                             + (f"\n{summary}" if summary else ""))
            else:
                shutil.rmtree(final_dir, ignore_errors=True)
            return

        shutil.rmtree(work_dir, ignore_errors=True)
        if returncode == 0:
            reason = f"abridge.py exited cleanly but produced {len(outputs)} output file(s), expected 1"
        else:
            errors = [l.strip() for l in lines if l.lstrip().startswith("[!]")]
            # abridge.py's own verdict when there is one: the last "[!]" line
            # can be a per-segment "retrying with ..." notice from a segment
            # still in flight, which says nothing about why the job failed.
            errors = [e for e in errors if e.startswith("[!] Failed to process")] or errors
            # Nothing marked "[!]" (a usage error, a missing input): its last line.
            plain = [l.strip() for l in lines if l.strip()]
            reason = (errors[-1].removeprefix("[!]").strip() if errors
                      else f"abridge.py exited with code {returncode}" + (f": {plain[-1]}" if plain else ""))
        message = f"{reason} -- see abridgerr.txt in System > Log Files"
        if self._update(nzo_id, save=True, status="Failed", finished=time.time(), fail_message=message):
            log(f"[!] Failed {job['name']!r}: {reason}")
            # The tail is usually enough to see what went wrong; the full
            # output is in abridgerr.debug.txt while Log Level is Debug.
            tail = "".join(l for l in lines[-FAILURE_TAIL_LINES:] if l.strip())
            arr_log.error(f"Failed to abridge {job['name']}: {reason}"
                          + (f"\nLast {FAILURE_TAIL_LINES} lines of abridge.py's output:\n{tail}" if tail else ""))


def _progress_from_line(line):
    m = _SEGMENT_RE.search(line)
    if m:
        done, total = int(m.group(1)), int(m.group(2))
        return _PRE_SEGMENTS + (_SEGMENTS_END - _PRE_SEGMENTS) * done / max(total, 1)
    for marker, pct in _PHASE_MARKERS:
        if marker in line:
            return pct
    return None
