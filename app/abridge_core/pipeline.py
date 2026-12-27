"""End-to-end single-pass streaming pipelines for light (uniform) and medium/heavy abridging."""

import os
import shutil
from fractions import Fraction

from .analyze import downsample_timeline
from .encode import (
    _SIDE_LAYOUT_FIX,
    audio_layout_filter,
    encode_uniform_light,
    plan_segment_frame_counts,
    stream_encode_audio,
    stream_encode_video,
    write_debug_overlay_ass,
)
from .probe import (
    _HW_DECODE_UNRELIABLE_CODECS,
    choose_audio_track,
    get_duration,
    probe_media,
)
from .runner import (
    EventWriter,
    cleanup_file,
    make_tempdir,
    mark_tempdir_kept,
    run,
)
from .subtitles import (
    canonical_lang,
    choose_subtitle_track,
    extract_embedded_subtitle,
    filter_sdh,
    gather_cross_lang_dialog_ranges,
    ocr_pgs_subtitle,
    parse_subtitles,
    write_srt,
)
from .timeline import (
    TimeMapper,
    build_segments_from_ranges,
    derive_speed_fractions,
    enforce_min_nondialog_duration,
    merge_and_pad,
    resolve_frame_rate_strategy,
    snap_segments_to_frame_grid,
    validate_speed,
)


def _fmt_secs(secs):
    m, s = divmod(secs, 60)
    return f"{int(m)}m{s:04.1f}s" if m else f"{s:.1f}s"


def _color_meta_from_info(info):
    return {
        "color_primaries": getattr(info, "color_primaries", ""),
        "color_transfer": getattr(info, "color_transfer", ""),
        "color_space": getattr(info, "color_space", ""),
        "color_range": getattr(info, "color_range", ""),
    }


def _mux_format_args(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mkv":
        return ["-f", "matroska"]
    if ext in (".mp4", ".mov", ".m4v"):
        return ["-f", "mp4"]
    return []


def process_one_light_mode(input_path, output_path, args, encoder_mode, vaapi_device,
                           events=None, media=None):
    events = events or EventWriter()
    tmpdir = None
    final_tmp = None
    try:
        print("Probing duration...")
        events.emit("phase", phase="probing")
        info = media if media is not None else probe_media(input_path)
        duration = info.duration
        print(f"Duration: {duration:.2f}s")

        source_fps_frac = info.video_fps_frac
        target_frac = Fraction(60000, 1001)
        dialog_frac, _, _ = derive_speed_fractions(source_fps_frac, target_frac)
        speed = float(dialog_frac)
        new_target_frac = min(source_fps_frac * dialog_frac, target_frac)
        new_target_fps = float(new_target_frac)
        print(f"Source fps: {float(source_fps_frac):.3f} ({source_fps_frac.numerator}/{source_fps_frac.denominator}).")
        print(f"--speed light: whole file at {speed:.4f}x -> {new_target_fps:.3f}fps "
              f"({new_target_frac.numerator}/{new_target_frac.denominator}).")

        audio_tracks = info.audio_tracks
        chosen_audio = choose_audio_track(
            audio_tracks, args.audio_track, lang=args.lang, canonical_lang_fn=canonical_lang
        ) if audio_tracks else None
        audio_abs_index = chosen_audio["abs_index"] if chosen_audio else None
        audio_lang = chosen_audio["lang"] if chosen_audio else None
        surround_fix = None
        channels_int = None
        if chosen_audio:
            print(f"Using audio track: stream #{chosen_audio['abs_index']} "
                  f"(lang={chosen_audio['lang']}, codec={chosen_audio['codec_name']}, "
                  f"channels={chosen_audio['channels']}).")
            channels_int = chosen_audio["channels"] if isinstance(chosen_audio["channels"], int) else None
            surround_fix = audio_layout_filter(channels_int, chosen_audio.get("channel_layout", ""))
        else:
            print("No audio track found in input -- output will be video-only.")

        hw_decode = not args.no_hw_decode and encoder_mode in ("qsv", "vaapi", "nvenc")
        if hw_decode and info.video_codec in _HW_DECODE_UNRELIABLE_CODECS:
            print(f"[!] Source codec {info.video_codec!r} has an unreliable {encoder_mode.upper()} hardware "
                  f"decoder -- forcing software decode for this file (hardware encode is unaffected).")
            hw_decode = False

        tmpdir = make_tempdir(getattr(args, "temp_dir", None))
        sub_entries = None
        sub_lang = None
        if args.embed_subs:
            tracks = info.subtitle_tracks
            chosen_sub = choose_subtitle_track(
                tracks, args.sub_track, lang=args.lang, input_path=input_path, events=events
            ) if tracks else None
            if chosen_sub and chosen_sub.get("needs_ocr"):
                extracted_path = ocr_pgs_subtitle(
                    input_path, chosen_sub["abs_index"], chosen_sub["lang"], tmpdir, events=events
                )
                if extracted_path:
                    sub_entries = parse_subtitles(extracted_path)
                    sub_lang = chosen_sub["lang"]
            elif chosen_sub:
                events.emit("phase", phase="extracting_subs")
                extracted_path = os.path.join(tmpdir, "embedded_subs.srt")
                extract_embedded_subtitle(input_path, chosen_sub["abs_index"], extracted_path)
                sub_entries = parse_subtitles(extracted_path)
                sub_lang = chosen_sub["lang"]
            if sub_entries:
                print(f"Loaded {len(sub_entries)} subtitle line(s); rescaling by /{speed:.4f} "
                      f"(uniform speed, no per-segment remapping needed).")

        video_out = output_path
        out_ext = os.path.splitext(output_path)[1] or ".mkv"
        _out_dir, _out_name = os.path.split(video_out)
        final_tmp = os.path.join(_out_dir, f".{_out_name}")
        target_video = os.path.join(tmpdir, "video_only" + out_ext) if sub_entries else final_tmp

        print("Encoding whole file (single-pass uniform speed)...")
        events.emit("phase", phase="encoding")
        used_encoder, used_bits = encode_uniform_light(
            input_path,
            target_video,
            speed_frac=dialog_frac,
            encoder_mode=encoder_mode,
            vaapi_device=vaapi_device,
            audio_stream_index=audio_abs_index,
            audio_channels=channels_int,
            audio_lang=audio_lang,
            hw_decode=hw_decode,
            surround_fix=surround_fix,
            crf=args.crf,
            qsv_quality=args.qsv_quality,
            vaapi_qp=args.vaapi_qp,
            nvenc_cq=args.nvenc_cq,
            video_codec=args.video_codec,
            source_is_10bit=info.is_10bit,
            color_meta=_color_meta_from_info(info),
        )
        print(f"Encoded uniform video ({args.video_codec} {used_bits}-bit via {used_encoder}).")

        if sub_entries:
            rescaled = [(s / speed, e / speed, text_lines) for s, e, text_lines in sub_entries if e > s]
            resynced_srt = os.path.join(tmpdir, "resynced.srt")
            write_srt(resynced_srt, rescaled)
            print("Muxing subtitles into output container...")
            events.emit("phase", phase="muxing")
            sub_codec = "mov_text" if out_ext.lower() in (".mp4", ".mov", ".m4v") else "srt"
            cmd = [
                "ffmpeg", "-nostdin", "-y", "-i", target_video, "-i", resynced_srt,
                "-map", "0:v", "-map", "0:a?", "-map", "1:0",
                "-c:v", "copy", "-c:a", "copy", "-c:s", sub_codec,
                "-metadata:s:s:0", f"language={sub_lang or 'und'}",
            ] + _mux_format_args(video_out) + [final_tmp]
            r = run(cmd)
            if r.returncode != 0:
                raise RuntimeError(f"Muxing subtitles failed:\n{r.stderr[-3000:]}")

        os.replace(final_tmp, video_out)
        final_tmp = None
        print(f"Done. Output video: {video_out}")
        try:
            new_duration = get_duration(video_out)
        except Exception:
            new_duration = duration / speed
        summary_line = (
            f"Total: {_fmt_secs(duration)} -> {_fmt_secs(new_duration)}  "
            f"(saved {_fmt_secs(max(0, duration - new_duration))}, "
            f"{(1 - new_duration / duration) * 100:.1f}% shorter)"
        )
        print("")
        print("=== Summary ===")
        print(summary_line)
        compact_segments = []
        if sub_entries:
            try:
                filtered_entries, _ = filter_sdh(sub_entries)
                if filtered_entries:
                    raw_ranges = [(s, e) for s, e, _ in filtered_entries]
                    keep_ranges = merge_and_pad(raw_ranges, args.pad, 0.0, duration)
                    segs = build_segments_from_ranges(duration, keep_ranges)
                    if args.min_nondialog_duration > 0:
                        segs = enforce_min_nondialog_duration(segs, args.min_nondialog_duration)
                    compact_segments = [[round(s, 3), round(e, 3), 1 if g else 0] for (s, e, g) in segs]
            except Exception:
                compact_segments = []
        _, min_spd_f, max_spd_f = derive_speed_fractions(source_fps_frac, target_frac)
        events.emit(
            "completed",
            output_path=video_out,
            summary=summary_line,
            segments=compact_segments,
            speeds={
                "dialog": round(speed, 6),
                "medium": round(float(min_spd_f), 6),
                "heavy": round(float(max_spd_f), 6),
            },
            final_duration_sec=round(new_duration, 2),
            encoder_used=used_encoder,
        )
        return True
    except Exception as e:
        print(f"[!] Failed to process {input_path}: {e}")
        events.emit("failed", error=str(e))
        return False
    finally:
        cleanup_file(final_tmp)
        if tmpdir:
            if not args.keep_temp:
                shutil.rmtree(tmpdir, ignore_errors=True)
            else:
                mark_tempdir_kept(tmpdir)


def process_one(input_path, output_path, args, encoder_mode, vaapi_device,
                events=None, media=None):
    events = events or EventWriter()
    tmpdir = None
    final_tmp = None
    try:
        print("Probing duration...")
        events.emit("phase", phase="probing")
        info = media if media is not None else probe_media(input_path)
        duration = info.duration
        print(f"Duration: {duration:.2f}s ({info.width}x{info.height}, {info.video_codec}, {info.pix_fmt or '8-bit'})")

        source_fps_frac = info.video_fps_frac
        source_fps = info.video_fps
        print(f"Source fps: {source_fps:.3f} ({source_fps_frac.numerator}/{source_fps_frac.denominator}, "
              f"from ffprobe).")

        target_frac = Fraction(60000, 1001)
        target_fps = float(target_frac)
        dialog_frac, min_frac, max_frac = derive_speed_fractions(source_fps_frac, target_frac)
        resolved_dialog_speed = float(dialog_frac)
        resolved_min_speed = float(min_frac)
        resolved_max_speed = float(max_frac)
        print(f"Target fps: {target_fps:.3f}. Derived speeds for this source -- "
              f"low={resolved_min_speed:.4f}x, high={resolved_max_speed:.4f}x, "
              f"dialog={resolved_dialog_speed:.4f}x")

        audio_tracks = info.audio_tracks
        chosen_audio = choose_audio_track(
            audio_tracks, args.audio_track, lang=args.lang, canonical_lang_fn=canonical_lang
        ) if audio_tracks else None
        audio_abs_index = chosen_audio["abs_index"] if chosen_audio else None
        surround_fix = None
        channels_int = None
        sample_rate_int = 48000
        if chosen_audio:
            print(f"Using audio track: stream #{chosen_audio['abs_index']} "
                  f"(lang={chosen_audio['lang']}, codec={chosen_audio['codec_name']}, "
                  f"channels={chosen_audio['channels']}, layout={chosen_audio.get('channel_layout') or 'unset'})")
            channels_int = chosen_audio["channels"] if isinstance(chosen_audio["channels"], int) else None
            sample_rate_int = int(chosen_audio.get("sample_rate") or 48000)
            surround_fix = audio_layout_filter(channels_int, chosen_audio.get("channel_layout", ""))
            if chosen_audio.get("channel_layout") in _SIDE_LAYOUT_FIX:
                print(f"  Relabeling {chosen_audio['channel_layout']} -> {surround_fix.split('=')[-1]} "
                      f"before AAC encoding (same channels, no downmix).")
        else:
            print("No audio track found in input -- output will be video-only.")

        hw_decode = not args.no_hw_decode and encoder_mode in ("qsv", "vaapi", "nvenc")
        if hw_decode and info.video_codec in _HW_DECODE_UNRELIABLE_CODECS:
            print(f"[!] Source codec {info.video_codec!r} has an unreliable {encoder_mode.upper()} hardware "
                  f"decoder -- forcing software decode for this file (hardware encode is unaffected).")
            hw_decode = False
        if hw_decode:
            print(f"Decoding on {encoder_mode.upper()} hardware "
                  "(pass --no-hw-decode to force software decode instead).")

        tmpdir = make_tempdir(getattr(args, "temp_dir", None))

        sub_entries = None
        sub_lang = None
        tracks = info.subtitle_tracks
        chosen = choose_subtitle_track(
            tracks, args.sub_track, lang=args.lang, input_path=input_path, events=events
        ) if tracks else None
        if chosen and chosen.get("needs_ocr"):
            extracted_path = ocr_pgs_subtitle(
                input_path, chosen["abs_index"], chosen["lang"], tmpdir, events=events
            )
            if extracted_path:
                sub_entries = parse_subtitles(extracted_path)
                sub_lang = chosen["lang"]
                print(f"Loaded {len(sub_entries)} subtitle line(s) from OCR'd bitmap track.")
        elif chosen:
            events.emit("phase", phase="extracting_subs")
            extracted_path = os.path.join(tmpdir, "embedded_subs.srt")
            print(f"Extracting embedded subtitle track (stream #{chosen['abs_index']}, "
                  f"lang={chosen['lang']}, codec={chosen['codec_name']})...")
            extract_embedded_subtitle(input_path, chosen["abs_index"], extracted_path)
            sub_entries = parse_subtitles(extracted_path)
            sub_lang = chosen["lang"]
            print(f"Loaded {len(sub_entries)} subtitle line(s) from embedded track.")

        if not sub_entries:
            raise RuntimeError(
                f"No usable subtitle track found in {input_path} (no embedded text-based "
                "subtitle track -- or bitmap track OCR wasn't available/consented to/produced "
                "no lines). Dialog detection requires subtitles."
            )

        sub_entries, dropped = filter_sdh(sub_entries)
        if dropped:
            print(f"Filtered out {dropped} hearing-impaired sound-cue line(s) "
                  f"(e.g. '[door creaks]') from dialog analysis; {len(sub_entries)} line(s) remain.")
        if not sub_entries:
            raise RuntimeError(
                f"No usable subtitle lines remained in {input_path} after filtering out "
                "hearing-impaired sound-cue lines."
            )

        raw_ranges = [(s, e) for s, e, _ in sub_entries]

        if not args.no_cross_lang_dialog_detection:
            extra_ranges = gather_cross_lang_dialog_ranges(input_path, tracks, sub_lang, tmpdir, events=events)
            if extra_ranges:
                print(f"Found {len(extra_ranges)} additional dialog-range cue(s) from other-language "
                      f"subtitle tracks (on-screen text/signage the {sub_lang} track correctly doesn't "
                      f"translate) -- merging into dialog detection.")
                raw_ranges = raw_ranges + extra_ranges

        keep_ranges = merge_and_pad(raw_ranges, args.pad, 0.0, duration)
        print(f"Merged into {len(keep_ranges)} dialog range(s).")

        segments = build_segments_from_ranges(duration, keep_ranges)
        if args.min_nondialog_duration > 0:
            before = len(segments)
            segments = enforce_min_nondialog_duration(segments, args.min_nondialog_duration)
            if len(segments) != before:
                print(f"Merged non-dialog segments shorter than {args.min_nondialog_duration}s into surrounding "
                      f"dialog: {before} -> {len(segments)} segment(s).")

        max_decimate = 2
        for sp in (dialog_frac, min_frac, max_frac):
            strat, n = resolve_frame_rate_strategy(source_fps_frac, sp, target_fps)
            if strat == "decimate" and n:
                max_decimate = max(max_decimate, n)
        segments = snap_segments_to_frame_grid(segments, source_fps, frame_quantum=max_decimate)
        print(f"Snapped {len(segments)} segment boundary/boundaries to the native frame grid.")

        for sp in sorted({dialog_frac, min_frac, max_frac}):
            validate_speed("speed", sp, source_fps_frac, target_fps)
            strat, n = resolve_frame_rate_strategy(source_fps_frac, sp, target_fps)
            label = {"passthrough": "exact, no correction needed",
                     "decimate": f"exact, keep 1 of every {n} frames",
                     "duplicate": f"exact, duplicate every frame {n}x"}[strat]
            print(f"  {float(sp)}x -> {label}")

        print(f"Built {len(segments)} segment(s): "
              f"{sum(1 for s in segments if s[2])} gap/non-dialog, "
              f"{sum(1 for s in segments if not s[2])} dialog.")

        debug_reaches_true_end = True
        if args.debug_segments:
            total = len(segments)
            if "-" in args.debug_segments:
                lo, hi = args.debug_segments.split("-", 1)
                lo, hi = int(lo), int(hi)
            else:
                n = int(args.debug_segments)
                lo = max(0, total // 2 - n // 2)
                hi = min(total - 1, lo + n - 1)
            lo = max(0, min(lo, total - 1))
            hi = max(lo, min(hi, total - 1))
            print(f"--debug-segments: keeping only original segment(s) {lo}-{hi} of {total}.")
            debug_reaches_true_end = (hi == total - 1)
            segments = segments[lo:hi + 1]

        gap_indices = [i for i, (s, e, is_gap) in enumerate(segments) if is_gap]
        segment_speed_frac = max_frac if args.speed == "heavy" else min_frac
        segment_speed = float(segment_speed_frac)
        total_gap_duration = sum(segments[i][1] - segments[i][0] for i in gap_indices)
        print(f"All {len(gap_indices)} non-dialog segment(s) ({total_gap_duration:.1f}s) -> "
              f"{segment_speed:.4f}x ({args.speed} speed-up, --speed {args.speed}).")
        speed_segments = [
            (s, e, segment_speed_frac if is_gap else dialog_frac)
            for (s, e, is_gap) in segments
        ]

        if resolved_dialog_speed != 1.0:
            print(f"Dialog parts will also be sped up {resolved_dialog_speed:.4f}x (audio pitch preserved via atempo).")

        # Pre-compute planned segment timeline if burning subtitles or speed overlay during single-pass encode.
        planned_frame_plan = plan_segment_frame_counts(speed_segments, source_fps_frac, target_fps)
        burn_srt_path = None
        if args.burn_subs:
            print("Preparing remapped subtitles for single-pass burn-in...")
            planned_measured = [
                (item["start"], item["end"], float(Fraction(item["planned_out_frames"]) / target_frac))
                for item in planned_frame_plan
            ]
            burn_mapper = TimeMapper(planned_measured)
            burn_remapped = []
            for (s, e, text_lines) in sub_entries:
                if e <= segments[0][0] or s >= segments[-1][1]:
                    continue
                ns, ne = burn_mapper.map(s), burn_mapper.map(e)
                if ne > ns:
                    burn_remapped.append((ns, ne, text_lines))
            if burn_remapped:
                burn_srt_path = os.path.join(tmpdir, "burn_remapped.srt")
                write_srt(burn_srt_path, burn_remapped)

        debug_ass_path = None
        if args.debug_speed_overlay:
            ass_entries = []
            cursor = 0.0
            for item in planned_frame_plan:
                dur = float(Fraction(item["planned_out_frames"]) / target_frac)
                ass_entries.append((cursor, cursor + dur, f"{float(item['speed_frac']):.2f}x"))
                cursor += dur
            debug_ass_path = os.path.join(tmpdir, "debug_overlay.ass")
            write_debug_overlay_ass(
                debug_ass_path, ass_entries,
                width=info.width or 1920, height=info.height or 1080,
            )

        n_segments = len(speed_segments)
        events.emit("segments_built", total=n_segments)
        events.emit("phase", phase="encoding")

        video_only_path = os.path.join(tmpdir, "video_only.mkv")
        log_every = max(1, min(10, n_segments // 20)) if n_segments > 20 else 1

        def _on_seg_done(seg_idx, total, out_count, item, frames_done, frames_total):
            completed = seg_idx + 1
            if completed == 1 or completed == total or completed % log_every == 0:
                is_gap = segments[seg_idx][2]
                tag = "gap" if is_gap else "dialog"
                sp_f = float(item["speed_frac"])
                if sp_f != 1.0:
                    tag += f" x{sp_f:.2f}"
                pct_f = min(100.0, frames_done * 100.0 / max(1, frames_total))
                print(f"  segment {completed}/{total} streamed ({tag}, {out_count} frames, {pct_f:.1f}%)")
            events.emit(
                "segment_done",
                index=seg_idx,
                completed=completed,
                total=total,
                frames_done=frames_done,
                frames_total=frames_total,
            )

        def _on_video_progress(seg_idx, total, frames_done, frames_total):
            events.emit(
                "segment_done",
                index=seg_idx,
                completed=seg_idx,
                total=total,
                frames_done=frames_done,
                frames_total=frames_total,
            )

        print(f"Single-pass streaming video encode ({args.video_codec}, {n_segments} segment(s))...")
        actual_out_frames, used_encoder, used_bits = stream_encode_video(
            input_path,
            video_only_path,
            speed_segments=speed_segments,
            source_fps_frac=source_fps_frac,
            target_frac=target_frac,
            width=info.width,
            height=info.height,
            source_is_10bit=info.is_10bit,
            encoder_mode=encoder_mode,
            vaapi_device=vaapi_device,
            hw_decode=hw_decode,
            video_codec=args.video_codec,
            crf=args.crf,
            qsv_quality=args.qsv_quality,
            vaapi_qp=args.vaapi_qp,
            nvenc_cq=args.nvenc_cq,
            color_meta=_color_meta_from_info(info),
            burn_srt_path=burn_srt_path,
            debug_ass_path=debug_ass_path,
            reaches_true_end=debug_reaches_true_end,
            on_segment_done=_on_seg_done,
            on_progress=_on_video_progress,
        )
        total_out_frames = sum(actual_out_frames)
        print(f"Video encode complete: {total_out_frames} frames "
              f"({args.video_codec} {used_bits}-bit via {used_encoder}).")

        durations = [float(Fraction(n) / target_frac) for n in actual_out_frames]
        measured_segments = [
            (start, end, dur)
            for (start, end, _), dur in zip(speed_segments, durations)
        ]

        audio_only_path = None
        if audio_abs_index is not None:
            print("Streaming audio matched to exact video frame counts...")
            events.emit("phase", phase="fitting_audio")
            audio_only_path = os.path.join(tmpdir, "audio.mka")
            stream_encode_audio(
                input_path,
                audio_only_path,
                audio_stream_index=audio_abs_index,
                channels=channels_int,
                sample_rate=sample_rate_int,
                surround_fix=surround_fix,
                audio_lang=chosen_audio["lang"],
                speed_segments=speed_segments,
                actual_out_frames=actual_out_frames,
                target_frac=target_frac,
                reaches_true_end=debug_reaches_true_end,
            )

        debug_srt_path = None
        if args.debug_speed_subtitle:
            print("Building debug speed subtitle track...")
            debug_entries = []
            cursor = 0.0
            for i, ((start, end, speed_factor), dur) in enumerate(zip(speed_segments, durations)):
                kind = "gap" if segments[i][2] else "dialog"
                text = f"seg {i+1}/{n_segments}: {kind} x{float(speed_factor):.2f}"
                debug_entries.append((cursor, cursor + dur, [text]))
                cursor += dur
            debug_srt_path = os.path.join(tmpdir, "debug_speed.srt")
            write_srt(debug_srt_path, debug_entries)

        mapper = TimeMapper(measured_segments) if sub_entries else None
        video_out = output_path
        _out_dir, _out_name = os.path.split(video_out)
        final_tmp = os.path.join(_out_dir, f".{_out_name}")

        tracks_to_embed = []
        if sub_entries:
            print("Remapping subtitle timestamps to new timeline...")
            events.emit("phase", phase="remapping_subs")
            resynced_srt = os.path.join(tmpdir, "resynced.srt")
            remapped = []
            for (s, e, text_lines) in sub_entries:
                if e <= segments[0][0] or s >= segments[-1][1]:
                    continue
                ns, ne = mapper.map(s), mapper.map(e)
                if ne > ns:
                    remapped.append((ns, ne, text_lines))
            write_srt(resynced_srt, remapped)
            if args.embed_subs and remapped:
                tracks_to_embed.append((resynced_srt, sub_lang or "und", None))
        if debug_srt_path:
            tracks_to_embed.append((debug_srt_path, "und", "debug speed"))

        input_args = ["-i", video_only_path]
        out_args = ["-map", "0:v:0", "-c:v", "copy"]
        if audio_only_path:
            input_args += ["-i", audio_only_path]
            out_args += ["-map", "1:a:0", "-c:a", "copy",
                         "-metadata:s:a:0", f"language={chosen_audio['lang']}"]
        first_sub_input = 2 if audio_only_path else 1
        for n, (srt_path, lang, title) in enumerate(tracks_to_embed):
            input_args += ["-i", srt_path]
            out_args += ["-map", f"{first_sub_input + n}:0", f"-metadata:s:s:{n}", f"language={lang}"]
            if title:
                out_args += [f"-metadata:s:s:{n}", f"title={title}"]
        if tracks_to_embed:
            ext = os.path.splitext(video_out)[1].lower()
            out_args += ["-c:s", "mov_text" if ext in (".mp4", ".mov", ".m4v") else "srt"]
        out_args += _mux_format_args(video_out) + [final_tmp]

        print("Muxing final container" + (f" with {len(tracks_to_embed)} subtitle track(s)"
                                          if tracks_to_embed else "") + "...")
        events.emit("phase", phase="muxing")
        cmd = ["ffmpeg", "-nostdin", "-y"] + input_args + out_args
        r = run(cmd)
        if r.returncode != 0:
            raise RuntimeError(f"Final mux failed:\n{r.stderr[-3000:]}")

        os.replace(final_tmp, video_out)
        final_tmp = None
        print(f"Done. Output video: {video_out}")
        if burn_srt_path:
            print("Subtitles were burned into the video frames (hardcoded, always visible).")
        if sub_entries and args.embed_subs:
            print("Resynced subtitles were embedded into the output container.")
        if debug_srt_path:
            print("Debug speed subtitle track was embedded into the output container.")

        orig_dialog = sum(e - s for (s, e, is_gap) in segments if not is_gap)
        orig_gap = sum(e - s for (s, e, is_gap) in segments if is_gap)
        new_dialog = sum(dur for (s, e, dur), (_, _, is_gap) in zip(measured_segments, segments) if not is_gap)
        new_gap = sum(dur for (s, e, dur), (_, _, is_gap) in zip(measured_segments, segments) if is_gap)
        try:
            final_total = get_duration(video_out)
        except Exception:
            final_total = new_dialog + new_gap
        orig_total = orig_dialog + orig_gap

        summary_lines = []
        if orig_dialog > 0:
            summary_lines.append(
                f"Dialog:     {_fmt_secs(orig_dialog)} -> {_fmt_secs(new_dialog)}  "
                f"(saved {_fmt_secs(max(0, orig_dialog - new_dialog))})"
            )
        if orig_gap > 0:
            summary_lines.append(
                f"Non-dialog: {_fmt_secs(orig_gap)} -> {_fmt_secs(new_gap)}  "
                f"(saved {_fmt_secs(max(0, orig_gap - new_gap))})"
            )
        pct = (1 - final_total / orig_total) * 100 if orig_total > 0 else 0
        summary_lines.append(
            f"Total:      {_fmt_secs(orig_total)} -> {_fmt_secs(final_total)}  "
            f"(saved {_fmt_secs(max(0, orig_total - final_total))}, {pct:.1f}% shorter)"
        )
        runtimes = None
        if not args.debug_segments:
            dialog_secs = orig_dialog / resolved_dialog_speed
            runtimes = {
                "light": round(orig_total / resolved_dialog_speed / 60, 2),
                "medium": round((dialog_secs + orig_gap / resolved_min_speed) / 60, 2),
                "heavy": round((dialog_secs + orig_gap / resolved_max_speed) / 60, 2),
            }
            summary_lines.append(
                f"Runtime by speed: light={runtimes['light']:.2f}m "
                f"medium={runtimes['medium']:.2f}m heavy={runtimes['heavy']:.2f}m"
            )

        print("")
        print("=== Summary ===")
        for line in summary_lines:
            print(line)
        timeline_bins = downsample_timeline(segments, duration, bins=160) if not args.debug_segments else []
        dialog_pct = round(orig_dialog / orig_total * 100.0, 1) if orig_total > 0 else 0.0
        compact_segments = (
            [[round(s, 3), round(e, 3), 1 if is_gap else 0] for (s, e, is_gap) in segments]
            if not args.debug_segments
            else []
        )
        events.emit(
            "completed",
            output_path=video_out,
            summary="\n".join(summary_lines),
            runtimes=runtimes,
            timeline=timeline_bins,
            segments=compact_segments,
            speeds={
                "dialog": round(resolved_dialog_speed, 6),
                "medium": round(resolved_min_speed, 6),
                "heavy": round(resolved_max_speed, 6),
            },
            dialog_pct=dialog_pct,
            final_duration_sec=round(final_total, 2),
            encoder_used=used_encoder,
        )
        return True
    except Exception as e:
        print(f"[!] Failed to process {input_path}: {e}")
        events.emit("failed", error=str(e))
        return False
    finally:
        cleanup_file(final_tmp)
        if tmpdir:
            if not args.keep_temp:
                shutil.rmtree(tmpdir, ignore_errors=True)
            else:
                mark_tempdir_kept(tmpdir)
