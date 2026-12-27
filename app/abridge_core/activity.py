"""
activity.py -- Fast sequence-busyness profiling for abridgerr's preview charts.

Uses fixed physical / dialog-relative scales (no per-movie 0-100% stretching)
so quiet dramas, flat CBR/fixed-GOP streams, and explosive action films remain
directly comparable apples-to-apples:
  1. audio_loudness   -- Sampled 8 kHz mono RMS dB relative to dialog (-14..+8 dB)
  2. audio_transients -- 100ms positive dB jumps on fixed physical scale (1..10 dB)
  3. video_bitrate    -- MKV Cues instantaneous bitrate ratio to median (0.4x..2.2x)
  4. video_cuts       -- MKV Cues keyframe rate ratio to median (0.5x..2.5x)
  5. combined         -- Auto-weighted blend excluding flat CBR / fixed-GOP signals
"""
import array
from concurrent.futures import ThreadPoolExecutor
import math
import os
import statistics
import subprocess

ACTIVITY_VERSION = 2
DEFAULT_BINS = 160
AUDIO_SAMPLE_COUNT = 80
AUDIO_SAMPLE_SEC = 1.5
AUDIO_SAMPLE_RATE = 8000
AUDIO_WORKERS = 4


def _clamp01(x):
    return round(min(1.0, max(0.0, float(x))), 3)


def _scale_linear(vals, lo, hi):
    span = float(hi - lo)
    if span <= 1e-9:
        return [0.0] * len(vals)
    return [_clamp01((v - lo) / span) if v is not None else 0.0 for v in vals]


def _resample_linear(vals, target_bins):
    """Upsamples/downsamples a coarse list of values smoothly onto target_bins."""
    n = len(vals)
    if n == 0 or target_bins <= 0:
        return []
    if n == target_bins:
        return list(vals)
    out = []
    for i in range(target_bins):
        pos = (i + 0.5) * n / target_bins - 0.5
        lo = max(0, min(n - 1, int(math.floor(pos))))
        hi = max(0, min(n - 1, lo + 1))
        frac = max(0.0, min(1.0, pos - lo))
        out.append(vals[lo] * (1.0 - frac) + vals[hi] * frac)
    return out


# ── Instant MKV Cues reader (~150ms, reads < 6MB from disk) ────────────────────

def _read_vint(data, pos, mask_marker=True):
    if pos >= len(data):
        raise ValueError("EOF in EBML vint")
    b = data[pos]
    if b == 0:
        raise ValueError("Invalid EBML vint 0x00")
    length = 1
    mask = 0x80
    while length <= 8 and not (b & mask):
        mask >>= 1
        length += 1
    if pos + length > len(data):
        raise ValueError("Truncated EBML vint")
    val = (b & (mask - 1)) if mask_marker else b
    for i in range(1, length):
        val = (val << 8) | data[pos + i]
    return val, pos + length


def _read_uint(data, pos, size):
    v = 0
    for i in range(size):
        v = (v << 8) | data[pos + i]
    return v


def parse_mkv_video_cues(path):
    """Reads the MKV Cues table directly from the file tail/head (~0.15s) and
    returns (points, file_size) where points is a sorted list of (time_sec, byte_pos)
    for the primary video track, or (None, 0) if unavailable."""
    try:
        file_size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(131072)
            if not head.startswith(b"\x1a\x45\xdf\xa3"):
                return None, 0
            ts_scale = 1_000_000
            idx = head.find(b"\x2a\xd7\xb1")
            if idx >= 0:
                try:
                    sz, p = _read_vint(head, idx + 3)
                    if 1 <= sz <= 8 and p + sz <= len(head):
                        ts_scale = _read_uint(head, p, sz)
                except ValueError:
                    pass

            tail_off = max(0, file_size - 6 * 1024 * 1024)
            f.seek(tail_off)
            tail = f.read()
            cues_rel = tail.rfind(b"\x1c\x53\xbb\x6b")
            if cues_rel >= 0:
                cues_abs = tail_off + cues_rel
                f.seek(cues_abs)
                hdr = f.read(16)
                csz, hlen = _read_vint(hdr, 4)
                if csz > 32 * 1024 * 1024:
                    return None, 0
                f.seek(cues_abs)
                buf = f.read(hlen + csz)
            else:
                cues_rel = head.find(b"\x1c\x53\xbb\x6b")
                if cues_rel < 0:
                    return None, 0
                csz, hlen = _read_vint(head, cues_rel + 4)
                if csz > 32 * 1024 * 1024:
                    return None, 0
                f.seek(cues_rel)
                buf = f.read(hlen + csz)
    except (OSError, ValueError):
        return None, 0

    try:
        csz, pos = _read_vint(buf, 4)
    except ValueError:
        return None, 0
    end = min(len(buf), pos + csz)

    by_track = {}
    while pos < end:
        try:
            eid, pos = _read_vint(buf, pos, mask_marker=False)
            esz, pos = _read_vint(buf, pos)
        except ValueError:
            break
        elem_end = min(end, pos + esz)
        if eid == 0xBB:  # CuePoint
            c_time = None
            tpos = []
            p = pos
            while p < elem_end:
                try:
                    sid, p = _read_vint(buf, p, mask_marker=False)
                    ssz, p = _read_vint(buf, p)
                except ValueError:
                    break
                if p + ssz > elem_end:
                    break
                if sid == 0xB3:  # CueTime
                    c_time = _read_uint(buf, p, ssz)
                elif sid == 0xB7:  # CueTrackPositions
                    q, qend = p, p + ssz
                    tr, cp = None, None
                    while q < qend:
                        try:
                            tid, q = _read_vint(buf, q, mask_marker=False)
                            tsz, q = _read_vint(buf, q)
                        except ValueError:
                            break
                        if q + tsz > qend:
                            break
                        if tid == 0xF7:
                            tr = _read_uint(buf, q, tsz)
                        elif tid == 0xF1:
                            cp = _read_uint(buf, q, tsz)
                        q += tsz
                    if tr is not None and cp is not None:
                        tpos.append((tr, cp))
                p += ssz
            if c_time is not None:
                sec = c_time * ts_scale / 1e9
                for tr, cp in tpos:
                    by_track.setdefault(tr, []).append((sec, cp))
        pos = elem_end

    if not by_track:
        return None, 0
    if 1 in by_track and len(by_track[1]) >= 20:
        pts = by_track[1]
    else:
        pts = max(by_track.values(), key=lambda lst: (lst[-1][0] - lst[0][0], len(lst)))
    pts.sort(key=lambda x: x[0])
    return pts, file_size


def extract_video_cue_metrics(path, duration, bins=DEFAULT_BINS):
    """Returns dict with fixed-ratio-scaled `video_bitrate` (0.4x..2.2x median)
    and `video_cuts` (0.5x..2.5x median) arrays, so flat CBR / fixed-GOP streams
    actually look flat instead of stretching rounding noise to 100%."""
    if duration <= 0 or bins <= 0:
        return None
    pts, file_size = parse_mkv_video_cues(path)
    if not pts or len(pts) < 20:
        return None

    bin_dur = duration / bins
    byte_acc = [0.0] * bins
    dur_acc = [0.0] * bins
    cut_counts = [0.0] * bins
    intervals = []

    for i in range(len(pts)):
        t0, p0 = pts[i]
        if i + 1 < len(pts):
            t1, p1 = pts[i + 1]
        else:
            t1, p1 = duration, file_size
        dt = t1 - t0
        dp = p1 - p0
        if dt <= 0.05 or dt > 60.0 or dp < 0:
            continue
        intervals.append(dt)

        kb = min(bins - 1, max(0, int(t0 / bin_dur)))
        cut_counts[kb] += 1.0

        bps = dp / dt
        b_lo = min(bins - 1, max(0, int(t0 / bin_dur)))
        b_hi = min(bins - 1, max(0, int(t1 / bin_dur)))
        for b in range(b_lo, b_hi + 1):
            bs = b * bin_dur
            be = (b + 1) * bin_dur
            ov = min(t1, be) - max(t0, bs)
            if ov > 0:
                byte_acc[b] += bps * ov
                dur_acc[b] += ov

    raw_bitrate = [
        (byte_acc[b] / dur_acc[b]) if dur_acc[b] > 0 else 0.0
        for b in range(bins)
    ]
    raw_cuts = [cut_counts[b] / bin_dur for b in range(bins)]

    nz_br = [v for v in raw_bitrate if v > 0]
    med_br = statistics.median(nz_br) if nz_br else 1.0
    br_cv = (statistics.pstdev(nz_br) / statistics.mean(nz_br)) if len(nz_br) > 5 and statistics.mean(nz_br) > 0 else 0.0
    video_is_cbr = br_cv < 0.14

    nz_cuts = [v for v in raw_cuts if v > 0]
    med_cuts = statistics.median(nz_cuts) if nz_cuts else 1.0
    iv_cv = (
        statistics.pstdev(intervals) / statistics.mean(intervals)
        if len(intervals) > 10 and statistics.mean(intervals) > 0
        else 0.0
    )
    video_fixed_gop = iv_cv < 0.12

    # Fixed physical ratio scales:
    # Bitrate: 0.4x median -> 0.0, 1.0x median -> 0.33, 2.2x median -> 1.0
    br_ratios = [(v / med_br) if med_br > 0 else 0.0 for v in raw_bitrate]
    # Keyframe density: 0.5x median -> 0.0, 1.0x median -> 0.25, 2.5x median -> 1.0
    cut_ratios = [(v / med_cuts) if med_cuts > 0 else 0.0 for v in raw_cuts]

    return {
        "video_bitrate": _scale_linear(br_ratios, 0.4, 2.2),
        "video_cuts": _scale_linear(cut_ratios, 0.5, 2.5),
        "video_is_cbr": video_is_cbr,
        "video_fixed_gop": video_fixed_gop,
        "video_bitrate_cv": round(br_cv, 3),
        "video_gop_cv": round(iv_cv, 3),
        "cue_count": len(pts),
    }


# ── Fast Sampled Audio Energy & Transients (~4-7s via `-ss` seeks) ─────────────

def _sample_audio_snippet(path, audio_abs_index, start_sec, dur_sec=AUDIO_SAMPLE_SEC):
    """Seeks to start_sec, decodes dur_sec of 8kHz mono s16le PCM, and returns
    (rms_db, transient_db_jump)."""
    cmd = [
        "ffmpeg", "-v", "error",
        "-ss", f"{start_sec:.2f}",
        "-t", f"{dur_sec:.2f}",
        "-i", str(path),
        "-vn", "-sn", "-dn",
        "-map", f"0:{audio_abs_index}",
        "-ac", "1", "-ar", str(AUDIO_SAMPLE_RATE),
        "-f", "s16le", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=15)
    except (subprocess.SubprocessError, OSError):
        return None
    raw = proc.stdout
    if len(raw) < 400:
        return None
    samples = array.array("h")
    if len(raw) % 2:
        raw = raw[:-1]
    samples.frombytes(raw)
    frame_len = AUDIO_SAMPLE_RATE // 10  # 800 samples = 100ms
    n_frames = len(samples) // frame_len
    if n_frames == 0:
        return None
    frame_dbs = []
    for i in range(n_frames):
        chunk = samples[i * frame_len:(i + 1) * frame_len]
        mean_sq = sum(s * s for s in chunk) / frame_len
        rms = math.sqrt(mean_sq) / 32768.0
        db = 20.0 * math.log10(max(rms, 1e-5))
        frame_dbs.append(db)

    sorted_dbs = sorted(frame_dbs)
    rms_db = sum(sorted_dbs[len(sorted_dbs) // 2:]) / max(1, len(sorted_dbs) - len(sorted_dbs) // 2)

    jumps = [max(0.0, frame_dbs[i] - frame_dbs[i - 1]) for i in range(1, len(frame_dbs))]
    if jumps:
        mean_jump = sum(jumps) / len(jumps)
        peak_jump = max(jumps)
        # Gate out near-silence noise floor so -65dB -> -55dB hiss doesn't look like gunfire
        gate = max(0.0, min(1.0, (rms_db + 42.0) / 18.0))
        transient = (mean_jump * 0.55 + peak_jump * 0.45) * gate
    else:
        transient = 0.0
    return rms_db, transient


def extract_sampled_audio_metrics(path, audio_abs_index, duration, dialog_bins=None,
                                  bins=DEFAULT_BINS, sample_count=AUDIO_SAMPLE_COUNT):
    """Samples `sample_count` short audio snippets evenly across the timeline in
    parallel and maps Loudness (dialog-relative dB) and Transients (fixed dB-jump
    scale) onto `bins` buckets."""
    if audio_abs_index is None or duration <= 5.0 or bins <= 0:
        return None
    n = max(16, min(int(sample_count), int(duration // 4)))
    starts = [max(0.0, (i + 0.5) * duration / n - AUDIO_SAMPLE_SEC * 0.5) for i in range(n)]

    with ThreadPoolExecutor(max_workers=AUDIO_WORKERS) as pool:
        results = list(pool.map(lambda t: _sample_audio_snippet(path, audio_abs_index, t), starts))

    valid_dbs = [r[0] for r in results if r is not None]
    if len(valid_dbs) < max(6, n // 4):
        return None
    median_db = statistics.median(valid_dbs)
    raw_dbs = [r[0] if r is not None else median_db for r in results]
    raw_trans = [r[1] if r is not None else 0.0 for r in results]

    dbs_binned = _resample_linear(raw_dbs, bins)
    trans_binned = _resample_linear(raw_trans, bins)

    # Calibrate loudness reference against this film's own dialog median dB
    # (falls back to clamped 65th percentile dBFS when PGS/no text subs).
    dialog_ref_db = None
    if dialog_bins and len(dialog_bins) == bins:
        dlg_vals = [dbs_binned[i] for i in range(bins) if dialog_bins[i] >= 0.5]
        if len(dlg_vals) >= 8:
            dialog_ref_db = statistics.median(dlg_vals)
    if dialog_ref_db is None:
        s_dbs = sorted(dbs_binned)
        p65 = s_dbs[int(len(s_dbs) * 0.65)]
        dialog_ref_db = max(-42.0, min(-20.0, p65))

    # Fixed dialog-relative loudness scale: -14 dB below dialog -> 0.0, +8 dB above -> 1.0
    loud_deltas = [db - dialog_ref_db for db in dbs_binned]
    norm_loud = _scale_linear(loud_deltas, -14.0, 8.0)

    # Fixed physical transient scale: 1.0 dB/100ms -> 0.0, 10.0 dB/100ms -> 1.0
    norm_trans = _scale_linear(trans_binned, 1.0, 10.0)

    return {
        "audio_loudness": norm_loud,
        "audio_transients": norm_trans,
        "dialog_ref_db": round(dialog_ref_db, 1),
        "audio_samples": len(valid_dbs),
    }


def analyze_activity(path, duration, audio_abs_index=None, dialog_bins=None, bins=DEFAULT_BINS):
    """Runs MKV Cues extraction + sampled audio analysis concurrently and builds
    all 5 fixed-scale sequence-busyness tracks plus in-film fast-forward busyness
    metrics (excluding trailing end credits)."""
    if duration <= 5.0:
        return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_vid = pool.submit(extract_video_cue_metrics, path, duration, bins)
        f_aud = pool.submit(extract_sampled_audio_metrics, path, audio_abs_index, duration, dialog_bins, bins)
        vid = f_vid.result()
        aud = f_aud.result()

    if not vid and not aud:
        return None

    weighted_sources = []
    if aud:
        weighted_sources.append((0.40, aud["audio_loudness"]))
        weighted_sources.append((0.35, aud["audio_transients"]))
    if vid:
        if not vid["video_is_cbr"]:
            weighted_sources.append((0.15, vid["video_bitrate"]))
        if not vid["video_fixed_gop"]:
            weighted_sources.append((0.10, vid["video_cuts"]))
    if not weighted_sources and vid:
        weighted_sources.append((1.0, vid["video_bitrate"]))

    total_w = sum(w for w, _ in weighted_sources) or 1.0
    combined = [
        round(sum(w * arr[i] for w, arr in weighted_sources) / total_w, 3)
        for i in range(bins)
    ]

    # Identify trailing end credits (everything after the last subtitle bin)
    credits_start_bin = None
    gap_busy_pct = None
    gap_busy_min = None
    if dialog_bins and len(dialog_bins) == bins:
        dlg_indices = [i for i, d in enumerate(dialog_bins) if d >= 0.2]
        if dlg_indices:
            last_dlg = max(dlg_indices)
            if last_dlg < bins - 1:
                credits_start_bin = last_dlg + 1
        end_bin = credits_start_bin if credits_start_bin is not None else bins
        gap_indices = [i for i in range(end_bin) if dialog_bins[i] < 0.5]
        if gap_indices:
            busy_bins = sum(1 for i in gap_indices if combined[i] >= 0.55)
            gap_busy_pct = round(busy_bins / len(gap_indices) * 100.0, 1)
            gap_busy_min = round(busy_bins * (duration / bins) / 60.0, 1)
        else:
            gap_busy_pct = 0.0
            gap_busy_min = 0.0

    return {
        "version": ACTIVITY_VERSION,
        "bins": bins,
        "combined": combined,
        "audio_loudness": aud["audio_loudness"] if aud else [],
        "audio_transients": aud["audio_transients"] if aud else [],
        "video_bitrate": vid["video_bitrate"] if vid else [],
        "video_cuts": vid["video_cuts"] if vid else [],
        "video_is_cbr": vid["video_is_cbr"] if vid else None,
        "video_fixed_gop": vid["video_fixed_gop"] if vid else None,
        "dialog_ref_db": aud["dialog_ref_db"] if aud else None,
        "credits_start_bin": credits_start_bin,
        "gap_busy_pct": gap_busy_pct,
        "gap_busy_min": gap_busy_min,
    }
