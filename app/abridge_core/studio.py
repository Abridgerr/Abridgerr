"""Detect and capture the opening studio/distributor vanity card from a movie."""

import os
from pathlib import Path
import subprocess

_SCAN_W = 160
_SCAN_H = 90
_SCAN_FPS = 3


def _decode_opening_gray(input_path, scan_sec=45.0, fps=_SCAN_FPS, skip_noref=True):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if skip_noref:
        cmd += ["-skip_frame", "noref"]
    cmd += [
        "-t", f"{scan_sec:.1f}",
        "-i", str(input_path),
        "-an", "-sn", "-dn",
        "-vf", f"fps={fps},scale={_SCAN_W}:{_SCAN_H}:flags=fast_bilinear,format=gray",
        "-f", "rawvideo",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=60)
    raw = proc.stdout or b""
    frame_size = _SCAN_W * _SCAN_H
    n = len(raw) // frame_size
    return [raw[i * frame_size:(i + 1) * frame_size] for i in range(n)]


def detect_studio_card_timestamp(input_path, scan_sec=45.0, fps=_SCAN_FPS):
    """Find the timestamp (seconds) of the first settled opening studio logo.

    Scans the opening `scan_sec` seconds at low resolution, locates the first
    sustained non-black vanity card segment, and selects the most stable frame
    with clear logo detail so animated intros (Universal, MGM, Warner Bros,
    Columbia, Paramount) land on their held logo while quick animated stingers
    (Netflix) land on the crisp static mark rather than transition ribbons.
    """
    frames = _decode_opening_gray(input_path, scan_sec=scan_sec, fps=fps, skip_noref=True)
    if len(frames) < 6:
        frames = _decode_opening_gray(input_path, scan_sec=scan_sec, fps=fps, skip_noref=False)
    n = len(frames)
    if n < 3:
        return 0.0 if n == 0 else round((n - 1) / (2.0 * fps), 2)

    w, h = _SCAN_W, _SCAN_H
    frame_size = w * h
    bright_frac = []
    mean_luma = []
    edges = []

    for f in frames:
        sample = f[::2]
        bf = sum(1 for b in sample if b > 28) / len(sample)
        ml = sum(sample) / len(sample)
        e_sum = 0
        e_cnt = 0
        for y in range(4, h - 4, 3):
            row = f[y * w:(y + 1) * w]
            for x in range(4, w - 5, 2):
                d = row[x + 1] - row[x]
                e_sum += d if d >= 0 else -d
                e_cnt += 1
        bright_frac.append(bf)
        mean_luma.append(ml)
        edges.append(e_sum / max(e_cnt, 1))

    motion = [0.0] * n
    stride_cnt = frame_size // 4
    for i in range(1, n):
        f1, f2 = frames[i - 1], frames[i]
        motion[i] = sum(abs(a - b) for a, b in zip(f1[::4], f2[::4])) / stride_cnt
    motion[0] = motion[1]

    smooth_motion = []
    for i in range(n):
        lo = max(0, i - 1)
        hi = min(n, i + 2)
        smooth_motion.append(sum(motion[lo:hi]) / (hi - lo))

    is_vis = [bright_frac[i] >= 0.012 or mean_luma[i] >= 8.0 for i in range(n)]
    # Bridge single-frame dips/flickers
    for i in range(1, n - 1):
        if is_vis[i - 1] and is_vis[i + 1]:
            is_vis[i] = True

    segs = []
    i = 0
    while i < n:
        if is_vis[i]:
            j = i
            while j < n and is_vis[j]:
                j += 1
            if (j - i) / fps >= 1.5:
                segs.append((i, j))
            i = j
        else:
            i += 1

    if not segs:
        # No clear non-black segment >= 1.5s; fall back to brightest frame
        best_i = max(range(n), key=lambda idx: bright_frac[idx])
        return round(best_i / fps, 2)

    seg = next((s for s in segs if (s[1] - s[0]) / fps >= 2.0), segs[0])
    s0, s1 = seg
    c0 = min(s0 + 1, s1 - 1)
    # Only trim fade-out frames if the segment actually returned to black before scan end
    c1 = s1 if s1 == n else max(c0 + 1, s1 - 2)

    # Find the FIRST stable plateau inside the opening segment.
    # Some films (e.g. RocknRolla, Sony->Columbia) chain multiple studio cards
    # without fading to black between them; picking the first sustained low-motion
    # plateau reliably captures the primary studio logo rather than later cards.
    min_sm = min(smooth_motion[c0:c1])
    thresh = max(2.2, min_sm * 1.65)

    def _find_plateaus(min_frames):
        found = []
        idx = c0
        while idx < c1:
            if smooth_motion[idx] <= thresh and bright_frac[idx] >= 0.015 and edges[idx] >= 0.25:
                end = idx
                while end < c1 and smooth_motion[end] <= thresh and bright_frac[end] >= 0.015:
                    end += 1
                if (end - idx) >= min_frames:
                    found.append((idx, end))
                idx = end
            else:
                idx += 1
        return found

    plateaus = _find_plateaus(3) or _find_plateaus(2)
    if plateaus:
        p0, p1 = plateaus[0]
        # Score frames within this first stable plateau for peak stillness + sharpness
        max_edge = max(edges[p0:p1]) or 1.0
        best_i = p0
        best_score = -1e9
        for idx in range(p0, p1):
            sm = smooth_motion[idx]
            stability = 1.0 / (1.0 + (sm / max(min_sm, 1.5)) ** 1.5)
            edge_norm = min(1.0, edges[idx] / max(max_edge * 0.6, 1.0))
            pos_frac = (idx - p0) / max(p1 - p0 - 1, 1)
            score = stability * (0.6 + 0.4 * edge_norm) + 0.05 * pos_frac
            if score > best_score:
                best_score = score
                best_i = idx
        return round(best_i / fps, 2)

    # Fallback when no sustained plateau exists (continuously animated intro)
    max_edge = max(edges[c0:c1]) or 1.0
    best_i = c0
    best_score = -1e9
    for idx in range(c0, c1):
        sm = smooth_motion[idx]
        stability = 1.0 / (1.0 + (sm / 1.5) ** 1.5)
        edge_norm = min(1.0, edges[idx] / max(max_edge * 0.5, 2.5))
        vis_ok = min(1.0, bright_frac[idx] / 0.025)
        score = stability * (0.55 + 0.45 * edge_norm) * vis_ok
        if score > best_score:
            best_score = score
            best_i = idx

    return round(best_i / fps, 2)


def extract_studio_card(input_path, output_jpg_path, timestamp=None, scan_sec=45.0, width=640):
    """Capture the studio card JPEG atomically and return the captured timestamp (seconds)."""
    src = Path(input_path)
    if not src.is_file():
        return None
    out = Path(output_jpg_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    ts = (
        max(0.0, float(timestamp))
        if timestamp is not None
        else detect_studio_card_timestamp(str(src), scan_sec=scan_sec)
    )

    tmp = out.parent / f".{out.name}.{os.getpid()}.tmp.jpg"
    try:
        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{ts:.2f}",
                "-i", str(src),
                "-frames:v", "1",
                "-an", "-sn", "-dn",
                "-vf", f"scale={int(width)}:-2",
                "-q:v", "3",
                str(tmp),
            ],
            check=False,
            capture_output=True,
            timeout=30,
        )
        if not tmp.is_file() or tmp.stat().st_size == 0:
            # Retry at 0.0s in case requested timestamp exceeded short clip duration
            if ts > 0.0:
                ts = 0.0
                subprocess.run(
                    [
                        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-i", str(src),
                        "-frames:v", "1",
                        "-an", "-sn", "-dn",
                        "-vf", f"scale={int(width)}:-2",
                        "-q:v", "3",
                        str(tmp),
                    ],
                    check=False,
                    capture_output=True,
                    timeout=30,
                )
        if not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            return None
        os.replace(str(tmp), str(out))
        return round(float(ts), 2)
    except Exception:
        tmp.unlink(missing_ok=True)
        return None
