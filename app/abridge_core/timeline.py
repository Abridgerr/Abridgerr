"""Timeline math: speed derivation, exact frame-rate strategies, segmentation, snapping, and TimeMapper."""

import bisect
import decimal
import os
import sys
from fractions import Fraction

from .probe import get_source_video_fps_fraction

_NTSC_EXACT_FRACTIONS = {
    23.976: "24000/1001",
    29.97: "30000/1001",
    47.952: "48000/1001",
    59.94: "60000/1001",
    119.88: "120000/1001",
}


def derive_speed_fractions(source_fps_frac, target_frac=Fraction(60000, 1001)):
    """Derives exact (dialog, medium, heavy) speed Fractions against target_frac so
    every speed maps to a clean small-integer frame ratio and dialog speed never
    slows a high-frame-rate (>30fps) source down below ~1.0x."""
    dialog = (target_frac / source_fps_frac) / 2
    while dialog < Fraction(9, 10):
        dialog *= 2
    return dialog, dialog * 2, dialog * 4


def derive_speeds(source_fps_frac, target_frac=Fraction(60000, 1001)):
    dialog, medium, heavy = derive_speed_fractions(source_fps_frac, target_frac)
    return float(dialog), float(medium), float(heavy)


def resolve_speed(input_path, speed_mode, source_fps_frac=None):
    fps_frac = source_fps_frac if source_fps_frac is not None else get_source_video_fps_fraction(input_path)
    dialog_speed, min_speed, max_speed = derive_speeds(fps_frac)
    if speed_mode == "heavy":
        return max_speed
    elif speed_mode == "light":
        return dialog_speed
    return min_speed


def format_speed_for_filename(speed):
    rounded = float(decimal.Decimal(str(speed)).quantize(decimal.Decimal("0.1"),
                                                         rounding=decimal.ROUND_HALF_UP))
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}"


def build_abridged_output_path(input_path, output_dir, speed_mode, source_fps_frac=None, video_codec="hevc"):
    stem = os.path.splitext(os.path.basename(input_path))[0]
    codec_tok = "H264" if (video_codec or "").lower() == "h264" else "HEVC"
    return os.path.join(output_dir, f"{stem}.ABRIDGED.{str(speed_mode).upper()}.{codec_tok}.mkv")


def fmt_hms(t):
    if t < 0:
        t = 0
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:02d}h{m:02d}m{s:05.2f}s"


def fps_arg_str(fps):
    for val, frac in _NTSC_EXACT_FRACTIONS.items():
        if abs(fps - val) < 0.005:
            return frac
    return str(fps)


def target_fps_fraction(fps):
    for val, frac_str in _NTSC_EXACT_FRACTIONS.items():
        if abs(fps - val) < 0.005:
            num, den = frac_str.split("/")
            return Fraction(int(num), int(den))
    return Fraction(fps).limit_denominator(100000)


def resolve_frame_rate_strategy(source_fps_frac, speed, target_fps):
    """Returns ('passthrough', None), ('decimate', n), ('duplicate', n), or (None, None)."""
    speed_frac = speed if isinstance(speed, Fraction) else Fraction(speed).limit_denominator(1000000)
    target_frac = target_fps_fraction(target_fps)
    effective = source_fps_frac * speed_frac
    ratio = target_frac / effective

    max_clean_n = 12
    if ratio == 1:
        return ("passthrough", None)
    if ratio.numerator == 1 and 1 < ratio.denominator <= max_clean_n:
        return ("decimate", ratio.denominator)
    if ratio.denominator == 1 and 1 < ratio.numerator <= max_clean_n:
        return ("duplicate", ratio.numerator)
    return (None, None)


def validate_speed(name, speed, source_fps_frac, target_fps):
    strategy, _ = resolve_frame_rate_strategy(source_fps_frac, speed, target_fps)
    if strategy is not None:
        return
    valid = []
    for n in range(1, 13):
        s_dup = target_fps_fraction(target_fps) / (source_fps_frac * n)
        if resolve_frame_rate_strategy(source_fps_frac, s_dup, target_fps)[0] is not None:
            valid.append(float(s_dup))
        s_dec = target_fps_fraction(target_fps) * n / source_fps_frac
        if resolve_frame_rate_strategy(source_fps_frac, s_dec, target_fps)[0] is not None:
            valid.append(float(s_dec))
    valid = sorted(set(round(v, 4) for v in valid))
    sys.exit(f"{name}={float(speed)} doesn't map cleanly onto this source's frame rate "
              f"({float(source_fps_frac):.3f}fps) at the target rate ({target_fps:.3f}fps).\n"
              f"Valid speeds for this source: {', '.join(f'{v:g}' for v in valid)}")


def merge_and_pad(ranges, pad, merge_gap, duration):
    if not ranges:
        return []
    padded = [(max(0.0, s - pad), min(duration, e + pad)) for s, e in sorted(ranges)]
    merged = [padded[0]]
    for s, e in padded[1:]:
        last_s, last_e = merged[-1]
        if s <= last_e + merge_gap:
            merged[-1] = (last_s, max(last_e, e))
        else:
            merged.append((s, e))
    return merged


def build_segments_from_ranges(duration, keep_normal_ranges):
    segments = []
    cursor = 0.0
    for s, e in keep_normal_ranges:
        if s > cursor:
            segments.append((cursor, s, True))
        if e > s:
            segments.append((s, e, False))
        cursor = max(cursor, e)
    if cursor < duration:
        segments.append((cursor, duration, True))
    return [(a, b, sp) for (a, b, sp) in segments if b - a > 0.02]


def enforce_min_nondialog_duration(segments, min_nondialog_duration):
    if not segments or min_nondialog_duration <= 0:
        return segments
    flagged = [(s, e, is_gap and (e - s) >= min_nondialog_duration) for (s, e, is_gap) in segments]
    merged = [list(flagged[0])]
    for s, e, is_gap in flagged[1:]:
        last = merged[-1]
        if is_gap == last[2]:
            last[1] = e
        else:
            merged.append([s, e, is_gap])
    return [(s, e, is_gap) for s, e, is_gap in merged]


def snap_segments_to_frame_grid(segments, fps, frame_quantum=2):
    """Snaps segment boundaries to multiples of frame_quantum source frames,
    dropping zero-length segments and merging adjacent same-type segments."""
    q = max(1, int(frame_quantum))
    out = []
    for (s, e, is_gap) in segments:
        start_frame = q * round(round(s * fps) / q)
        end_frame = q * round(round(e * fps) / q)
        if end_frame <= start_frame:
            continue
        if out and out[-1][2] == is_gap:
            out[-1] = (out[-1][0], end_frame / fps, is_gap)
        else:
            out.append((start_frame / fps, end_frame / fps, is_gap))
    return out


class TimeMapper:
    def __init__(self, segments):
        self.segments = segments
        self.orig_starts = []
        self.new_starts = []
        new_cursor = 0.0
        for (s, e, actual_new_duration) in segments:
            self.orig_starts.append(s)
            self.new_starts.append(new_cursor)
            new_cursor += actual_new_duration
        self.total_new = new_cursor

    def map(self, t):
        idx = bisect.bisect_right(self.orig_starts, t) - 1
        idx = max(0, min(idx, len(self.segments) - 1))
        s, e, actual_new_duration = self.segments[idx]
        t_clamped = min(max(t, s), e)
        orig_dur = e - s
        offset = (t_clamped - s) * (actual_new_duration / orig_dur) if orig_dur > 0 else 0.0
        return self.new_starts[idx] + offset


def _speed_pair_for_mode(mode, dialog_speed, min_speed, max_speed):
    m = (mode or "").lower()
    if m == "light":
        return float(dialog_speed), float(dialog_speed)
    if m == "medium":
        return float(dialog_speed), float(min_speed)
    if m == "heavy":
        return float(dialog_speed), float(max_speed)
    return 1.0, 1.0


def remap_time_between_speeds(t_old_sec, old_speed, new_speed, segments,
                              dialog_speed, min_speed, max_speed):
    """Maps a playback position `t_old_sec` from `old_speed` to the exact same
    source frame in `new_speed` using `(orig_start, orig_end, is_gap)` segments."""
    if t_old_sec <= 0 or not segments or old_speed == new_speed:
        return max(0.0, float(t_old_sec))

    old_d, old_g = _speed_pair_for_mode(old_speed, dialog_speed, min_speed, max_speed)
    new_d, new_g = _speed_pair_for_mode(new_speed, dialog_speed, min_speed, max_speed)

    # 1) Invert old_out -> orig_t
    orig_t = None
    out_cursor = 0.0
    for seg in segments:
        s, e, is_gap = float(seg[0]), float(seg[1]), bool(seg[2])
        if e <= s:
            continue
        spd = old_g if is_gap else old_d
        seg_out = (e - s) / spd
        if t_old_sec <= out_cursor + seg_out:
            orig_t = s + (t_old_sec - out_cursor) * spd
            break
        out_cursor += seg_out
    if orig_t is None:
        orig_t = float(segments[-1][1])

    # 2) Forward map orig_t -> new_out
    new_cursor = 0.0
    for seg in segments:
        s, e, is_gap = float(seg[0]), float(seg[1]), bool(seg[2])
        if e <= s:
            continue
        spd = new_g if is_gap else new_d
        if orig_t <= e:
            clamped = max(s, orig_t)
            return round(new_cursor + (clamped - s) / spd, 3)
        new_cursor += (e - s) / spd
    return round(new_cursor, 3)


def remap_time_from_bins(t_old_sec, old_speed, new_speed, dialog_bins, duration_sec,
                         dialog_speed, min_speed, max_speed):
    """Approximate fallback remapper using downsampled dialog-fraction bins
    when exact segment boundaries aren't available."""
    if t_old_sec <= 0 or not dialog_bins or duration_sec <= 0 or old_speed == new_speed:
        return max(0.0, float(t_old_sec))

    old_d, old_g = _speed_pair_for_mode(old_speed, dialog_speed, min_speed, max_speed)
    new_d, new_g = _speed_pair_for_mode(new_speed, dialog_speed, min_speed, max_speed)
    bin_dur = float(duration_sec) / len(dialog_bins)

    old_cursor = 0.0
    new_cursor = 0.0
    for frac_raw in dialog_bins:
        frac = min(1.0, max(0.0, float(frac_raw)))
        d_part = bin_dur * frac
        g_part = bin_dur * (1.0 - frac)
        old_b = d_part / old_d + g_part / old_g
        new_b = d_part / new_d + g_part / new_g
        if t_old_sec <= old_cursor + old_b:
            ratio = (t_old_sec - old_cursor) / old_b if old_b > 0 else 0.0
            return round(new_cursor + ratio * new_b, 3)
        old_cursor += old_b
        new_cursor += new_b
    return round(new_cursor, 3)
