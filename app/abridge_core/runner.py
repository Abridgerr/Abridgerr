"""Subprocess execution, signal/tempdir lifecycle, thread-safe warnings, and structured JSON-Lines event IPC."""

import json
import os
import shutil
import subprocess
import tempfile
import threading

_active_procs = set()
_active_procs_lock = threading.Lock()
_interrupted = threading.Event()

_warned = set()
_warned_lock = threading.Lock()

_KEEP_MARKER = ".keep"


def warn_once(key, message):
    with _warned_lock:
        if key not in _warned:
            print(message)
            _warned.add(key)


def kill_active_procs():
    with _active_procs_lock:
        procs = list(_active_procs)
    for p in procs:
        try:
            p.terminate()
        except OSError:
            pass
    for p in procs:
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                p.kill()
            except OSError:
                pass
        except OSError:
            pass


def register_proc(proc):
    with _active_procs_lock:
        _active_procs.add(proc)


def unregister_proc(proc):
    with _active_procs_lock:
        _active_procs.discard(proc)


def run(cmd, capture=False, env=None):
    # errors="replace": ffmpeg echoes source metadata to stderr as raw bytes,
    # and non-UTF-8 tags (e.g. Latin-1 track titles) would otherwise raise UnicodeDecodeError.
    kwargs = dict(stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace", env=env)
    if capture:
        kwargs["stdout"] = subprocess.PIPE
    proc = subprocess.Popen(cmd, **kwargs)
    register_proc(proc)
    try:
        stdout, stderr = proc.communicate()
    finally:
        unregister_proc(proc)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


class EventWriter:
    """Thread-safe JSON-Lines writer for structured progress/result IPC."""

    def __init__(self, path=None):
        self.path = path
        self._lock = threading.Lock()

    def emit(self, event, **fields):
        if not self.path:
            return
        payload = {"event": event, **fields}
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass


def write_pidfile(tmpdir):
    with open(os.path.join(tmpdir, ".pid"), "w") as f:
        f.write(str(os.getpid()))


def mark_tempdir_kept(tmpdir):
    """Marks tmpdir so later cleanup_stale_tempdirs() runs leave it alone."""
    try:
        with open(os.path.join(tmpdir, _KEEP_MARKER), "w"):
            pass
    except OSError:
        pass
    print(f"Temp files kept at: {tmpdir}")


def _pid_is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def cleanup_stale_tempdirs(base_dir=None):
    base = base_dir or tempfile.gettempdir()
    try:
        entries = os.listdir(base)
    except OSError:
        return
    removed = []
    for name in entries:
        if not name.startswith("abridge_"):
            continue
        path = os.path.join(base, name)
        if not os.path.isdir(path):
            continue
        if os.path.exists(os.path.join(path, _KEEP_MARKER)):
            continue
        pidfile = os.path.join(path, ".pid")
        stale = True
        if os.path.exists(pidfile):
            try:
                with open(pidfile) as f:
                    pid = int(f.read().strip())
                stale = not _pid_is_alive(pid)
            except (ValueError, OSError):
                stale = True
        if stale:
            shutil.rmtree(path, ignore_errors=True)
            removed.append(name)
    if removed:
        print(f"Cleaned up {len(removed)} leftover temp dir(s) from a previous interrupted run: "
              f"{', '.join(removed)}")


def make_tempdir(base_dir=None):
    if base_dir:
        os.makedirs(base_dir, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="abridge_", dir=base_dir or None)
    write_pidfile(tmpdir)
    return tmpdir


def cleanup_file(path):
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass
