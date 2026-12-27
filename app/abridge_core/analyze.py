"""Fast subtitle-only analysis for UI runtime previews, track discovery, and dialog timeline bars."""

import os
import shutil
from fractions import Fraction

from .activity import ACTIVITY_VERSION, analyze_activity
from .probe import choose_audio_track, probe_media
from .runner import make_tempdir
from .subtitles import (
    canonical_lang,
    choose_subtitle_track,
    extract_embedded_subtitle,
    filter_sdh,
    gather_cross_lang_dialog_ranges,
    ocr_pgs_subtitle,
    parse_subtitles,
)
from .timeline import (
    build_segments_from_ranges,
    derive_speeds,
    enforce_min_nondialog_duration,
    merge_and_pad,
)


def downsample_timeline(segments, duration, bins=160):
    """Compresses arbitrary segment lists into `bins` buckets in [0..1]
    representing the fraction of each bucket that is dialog (0.0 = pure gap,
    1.0 = pure dialog), keeping API payloads small and fast to render."""
    if not segments or duration <= 0 or bins <= 0:
        return []
    bin_dur = duration / bins
    out = []
    idx = 0
    n = len(segments)
    for b in range(bins):
        b_start = b * bin_dur
        b_end = (b + 1) * bin_dur
        dialog_sec = 0.0
        while idx < n and segments[idx][1] <= b_start:
            idx += 1
        k = idx
        while k < n and segments[k][0] < b_end:
            s, e, is_gap = segments[k]
            if not is_gap:
                ov = min(e, b_end) - max(s, b_start)
                if ov > 0:
                    dialog_sec += ov
            k += 1
        out.append(round(min(1.0, max(0.0, dialog_sec / bin_dur)), 2))
    return out


def analyze_media(input_path, lang=None, sub_track=None, audio_track=None,
                  pad=0.5, min_nondialog_duration=2.0, cross_lang=True, progress_cb=None):
    """Probes tracks and (when a text subtitle track is available) extracts
    subtitles to estimate Light/Medium/Heavy runtimes and a dialog timeline
    without running any video encoding or slow PGS OCR."""
    def _emit(phase, pct, msg):
        if progress_cb:
            progress_cb(phase, pct, msg)

    _emit("probing", 10.0, f"Probing streams for {os.path.basename(input_path)}...")
    info = probe_media(input_path)
    duration = info.duration
    _emit(
        "probing", 20.0,
        f"Duration {duration / 60.0:.1f}m · {info.video_codec} {info.video_fps:.3f}fps · "
        f"{len(info.audio_tracks)} audio, {len(info.subtitle_tracks)} subtitle tracks",
    )
    target_frac = Fraction(60000, 1001)
    dialog_speed, min_speed, max_speed = derive_speeds(info.video_fps_frac, target_frac)

    chosen_audio = None
    if info.audio_tracks:
        try:
            chosen_audio = choose_audio_track(
                info.audio_tracks, audio_track, lang=lang, canonical_lang_fn=canonical_lang
            )
        except SystemExit:
            chosen_audio = info.audio_tracks[0]

    chosen_sub = None
    if info.subtitle_tracks:
        try:
            chosen_sub = choose_subtitle_track(
                info.subtitle_tracks, sub_track, lang=lang, input_path=input_path
            )
        except SystemExit:
            chosen_sub = info.subtitle_tracks[0]

    result = {
        "duration_sec": round(duration, 2),
        "video_codec": info.video_codec,
        "video_fps": round(info.video_fps, 3),
        "audio_tracks": info.audio_tracks,
        "subtitle_tracks": info.subtitle_tracks,
        "selected_audio_index": (
            info.audio_tracks.index(chosen_audio) if chosen_audio in info.audio_tracks else None
        ),
        "selected_sub_index": (
            next((i for i, t in enumerate(info.subtitle_tracks)
                  if chosen_sub and t["abs_index"] == chosen_sub["abs_index"]), None)
        ),
        "runtimes": {
            "light": round(duration / dialog_speed / 60.0, 2),
            "medium": None,
            "heavy": None,
        },
        "dialog_pct": None,
        "timeline": [],
        "activity": None,
        "needs_ocr": bool(chosen_sub and not chosen_sub.get("is_text")),
        "ocr_attempted": False,
        "note": None,
    }

    audio_abs = chosen_audio["abs_index"] if chosen_audio else None

    if not chosen_sub:
        result["note"] = "No usable subtitle track found for dialog analysis."
        _emit("analyzing_activity", 55.0, "No usable subtitle track -- profiling audio & MKV cues...")
        result["activity"] = analyze_activity(input_path, duration, audio_abs_index=audio_abs)
        _emit("completed", 100.0, "Activity profiling complete (no subtitles).")
        return result

    tmpdir = make_tempdir()
    try:
        srt_path = os.path.join(tmpdir, "analyze.srt")
        if chosen_sub.get("is_text"):
            _emit(
                "extracting_subs", 30.0,
                f"Extracting text subtitle track #{chosen_sub['abs_index']} ({chosen_sub['lang']})...",
            )
            extract_embedded_subtitle(input_path, chosen_sub["abs_index"], srt_path)
        else:
            result["ocr_attempted"] = True
            _emit(
                "ocring_subs", 30.0,
                f"Extracting & OCRing PGS subtitle track #{chosen_sub['abs_index']} ({chosen_sub['lang']}) via pgsrip/Tesseract...",
            )
            ocr_srt = ocr_pgs_subtitle(input_path, chosen_sub["abs_index"], chosen_sub["lang"], tmpdir)
            if not ocr_srt or not os.path.isfile(ocr_srt):
                result["note"] = (
                    f"PGS OCR failed for track #{chosen_sub['abs_index']} ({chosen_sub['lang']}); "
                    f"showing activity profile without dialog timeline."
                )
                _emit("analyzing_activity", 60.0, "PGS OCR unavailable -- profiling audio & MKV cues...")
                result["activity"] = analyze_activity(input_path, duration, audio_abs_index=audio_abs)
                _emit("completed", 100.0, "Activity profiling complete (PGS OCR failed).")
                return result
            srt_path = ocr_srt

        entries = parse_subtitles(srt_path)
        entries, sdh_dropped = filter_sdh(entries)
        _emit("extracting_subs", 45.0, f"Parsed {len(entries)} dialog lines (dropped {sdh_dropped} SDH cues).")
        if not entries:
            result["note"] = "No dialogue lines remained after SDH filtering."
            _emit("analyzing_activity", 60.0, "Profiling audio & MKV cues...")
            result["activity"] = analyze_activity(input_path, duration, audio_abs_index=audio_abs)
            _emit("completed", 100.0, "Analysis complete.")
            return result
        raw_ranges = [(s, e) for s, e, _ in entries]
        if cross_lang:
            # Only use fast text-based alternate tracks for interactive preview.
            text_tracks = [t for t in info.subtitle_tracks if t.get("is_text")]
            extra = gather_cross_lang_dialog_ranges(input_path, text_tracks, chosen_sub["lang"], tmpdir)
            if extra:
                raw_ranges = raw_ranges + extra

        keep_ranges = merge_and_pad(raw_ranges, pad, 0.0, duration)
        segments = build_segments_from_ranges(duration, keep_ranges)
        if min_nondialog_duration > 0:
            segments = enforce_min_nondialog_duration(segments, min_nondialog_duration)

        orig_dialog = sum(e - s for (s, e, is_gap) in segments if not is_gap)
        orig_gap = sum(e - s for (s, e, is_gap) in segments if is_gap)
        orig_total = orig_dialog + orig_gap or duration
        dialog_secs = orig_dialog / dialog_speed
        result["runtimes"] = {
            "light": round(orig_total / dialog_speed / 60.0, 2),
            "medium": round((dialog_secs + orig_gap / min_speed) / 60.0, 2),
            "heavy": round((dialog_secs + orig_gap / max_speed) / 60.0, 2),
        }
        result["dialog_pct"] = round(orig_dialog / orig_total * 100.0, 1) if orig_total > 0 else 0.0
        result["timeline"] = downsample_timeline(segments, duration, bins=160)
        result["segments"] = [[round(s, 3), round(e, 3), 1 if is_gap else 0] for (s, e, is_gap) in segments]
        result["speeds"] = {
            "dialog": round(dialog_speed, 6),
            "medium": round(min_speed, 6),
            "heavy": round(max_speed, 6),
        }
        _emit("analyzing_activity", 60.0, f"Dialog {result['dialog_pct']}% -- profiling audio loudness/transients & MKV cues...")
        result["activity"] = analyze_activity(
            input_path, duration, audio_abs_index=audio_abs, dialog_bins=result["timeline"], bins=160
        )
        _emit("completed", 100.0, "Analysis complete.")
        return result
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
