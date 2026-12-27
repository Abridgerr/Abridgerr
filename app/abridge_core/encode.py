"""FFmpeg single-pass streaming video/audio encoding and hardware acceleration probing/fallback."""

from collections import deque
import math
import os
import subprocess
import threading
from fractions import Fraction

from .runner import _interrupted, register_proc, run, unregister_proc, warn_once
from .subtitles import ffmpeg_escape_filter_path
from .timeline import fps_arg_str, resolve_frame_rate_strategy, target_fps_fraction

_INT_MAX = 2_147_483_647
_PCM_CHUNK_BYTES = 65536

_SIDE_LAYOUT_FIX = {
    "5.1(side)": "5.1",
    "6.1(front)": "6.1",
    "7.1(wide)": "7.1",
    "7.1(wide-side)": "7.1",
}
_CHANNELS_TO_SAFE_LAYOUT = {6: "5.1", 8: "7.1"}
_VALID_COLOR_IGNORE = {"", "unknown", "reserved", "unspecified"}


def encoder_listed(vendor, video_codec):
    r = run(["ffmpeg", "-hide_banner", "-encoders"], capture=True)
    if vendor == "cpu":
        name = "libx264" if video_codec == "h264" else "libx265"
    else:
        name = f"{video_codec}_{vendor}"
    return name in r.stdout


def hwaccel_decode_args(encoder_mode, vaapi_device="/dev/dri/renderD128", output_hw_frames=False):
    """Input-side hardware decode flags. When `output_hw_frames=False` (used by
    rawvideo pipe decoders), Intel uses VAAPI so FFmpeg automatically downloads
    decoded frames to system RAM (nv12/p010le) without a QSV format mismatch."""
    if encoder_mode == "qsv":
        if output_hw_frames:
            return ["-init_hw_device", "qsv=hw", "-hwaccel", "qsv", "-hwaccel_device", "hw",
                    "-hwaccel_output_format", "qsv"]
        return ["-init_hw_device", f"vaapi=va:{vaapi_device}", "-hwaccel", "vaapi", "-hwaccel_device", "va"]
    if encoder_mode == "vaapi":
        args = ["-init_hw_device", f"vaapi=va:{vaapi_device}", "-hwaccel", "vaapi", "-hwaccel_device", "va"]
        if output_hw_frames:
            args += ["-hwaccel_output_format", "vaapi"]
        return args
    if encoder_mode == "nvenc":
        args = ["-hwaccel", "cuda"]
        if output_hw_frames:
            args += ["-hwaccel_output_format", "cuda"]
        return args
    return []


def _color_meta_args(color_meta):
    if not color_meta:
        return []
    args = []
    for key, flag in (
        ("color_primaries", "-color_primaries"),
        ("color_transfer", "-color_trc"),
        ("color_space", "-colorspace"),
        ("color_range", "-color_range"),
    ):
        val = (color_meta.get(key) or "").strip().lower()
        if val and val not in _VALID_COLOR_IGNORE:
            args += [flag, val]
    return args


def video_encode_args(encoder_mode, speed=1.0, burn_srt_path=None, debug_ass_path=None,
                      vaapi_device="/dev/dri/renderD128", hw_decode=False,
                      crf=20, qsv_quality=20, vaapi_qp=20, nvenc_cq=20,
                      video_codec="hevc", bit_depth=None, source_is_10bit=False, color_meta=None):
    """Builds `(global_args, vf, codec_args)` for single-pass continuous encoding
    with B-frames (`-bf 3`) and 10-bit HEVC (`main10`) by default."""
    eff_bit_depth = (10 if video_codec == "hevc" else 8) if bit_depth is None else (
        10 if (video_codec == "hevc" and bit_depth >= 10) else 8
    )

    vf_parts = []
    if speed != 1.0:
        sp_frac = speed if isinstance(speed, Fraction) else Fraction(speed).limit_denominator(1000000)
        vf_parts.append(f"setpts={sp_frac.denominator}/{sp_frac.numerator}*PTS")

    needs_sw_filters = bool(burn_srt_path or debug_ass_path)
    if hw_decode and needs_sw_filters:
        vf_parts.append("hwdownload")
        vf_parts.append("format=p010le" if source_is_10bit else "format=nv12")

    if debug_ass_path:
        esc = ffmpeg_escape_filter_path(debug_ass_path)
        vf_parts.append(f"ass='{esc}'")

    if burn_srt_path:
        esc = ffmpeg_escape_filter_path(burn_srt_path)
        style = ("FontName=DejaVu Sans,FontSize=22,PrimaryColour=&H00FFFFFF&,"
                 "OutlineColour=&H00000000&,BorderStyle=1,Outline=2,Shadow=0,MarginV=28")
        vf_parts.append(f"subtitles='{esc}':force_style='{style}'")

    upload_fmt = "p010le" if (eff_bit_depth == 10 and source_is_10bit) else "nv12"
    skip_upload = hw_decode and not needs_sw_filters and eff_bit_depth == 8

    if encoder_mode == "qsv":
        global_args = ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]
        if not skip_upload:
            if eff_bit_depth == 10 and not source_is_10bit:
                # Upload 8-bit nv12 and convert to 10-bit p010le on Intel VPP GPU hardware
                # (zero CPU swscale overhead and half the host->GPU upload bandwidth).
                vf_parts.append("format=nv12,hwupload=extra_hw_frames=64,vpp_qsv=format=p010le")
            else:
                vf_parts.append(f"format={upload_fmt},hwupload=extra_hw_frames=64")
        codec_args = ["-c:v", f"{video_codec}_qsv"]
        if video_codec == "hevc" and eff_bit_depth == 10:
            codec_args += ["-profile:v", "main10"]
        codec_args += ["-preset", "medium", "-global_quality", str(qsv_quality), "-bf", "3"]
    elif encoder_mode == "vaapi":
        global_args = ["-init_hw_device", f"vaapi=va:{vaapi_device}", "-filter_hw_device", "va"]
        if not skip_upload:
            va_fmt = "p010le" if eff_bit_depth == 10 else "nv12"
            vf_parts.append(f"format={va_fmt},hwupload")
        codec_args = ["-c:v", f"{video_codec}_vaapi"]
        if video_codec == "hevc" and eff_bit_depth == 10:
            codec_args += ["-profile:v", "main10"]
        codec_args += ["-qp", str(vaapi_qp), "-bf", "3"]
    elif encoder_mode == "nvenc":
        global_args = []
        codec_args = ["-c:v", f"{video_codec}_nvenc"]
        if video_codec == "hevc" and eff_bit_depth == 10:
            codec_args += ["-profile:v", "main10", "-pix_fmt", "p010le"]
        else:
            codec_args += ["-pix_fmt", "nv12"]
        codec_args += ["-preset", "p6", "-rc", "vbr", "-cq", str(nvenc_cq), "-bf", "3"]
    else:
        global_args = []
        if video_codec == "hevc":
            pix = "yuv420p10le" if eff_bit_depth == 10 else "yuv420p"
            vf_parts.append(f"format={pix}")
            codec_args = ["-c:v", "libx265", "-pix_fmt", pix]
            if eff_bit_depth == 10:
                codec_args += ["-profile:v", "main10"]
            codec_args += ["-preset", "medium", "-crf", str(crf)]
        else:
            vf_parts.append("format=yuv420p")
            codec_args = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", str(crf)]

    codec_args += _color_meta_args(color_meta)
    vf = ",".join(vf_parts) if vf_parts else None
    return global_args, vf, codec_args


def _fallback_encoder_mode(mode, video_codec):
    if mode == "qsv":
        return "vaapi" if encoder_listed("vaapi", video_codec) else "cpu"
    return "cpu"


def probe_encoder(vendor, video_codec, vaapi_device="/dev/dri/renderD128", bit_depth=None):
    """Tests whether `vendor` can encode a 1-frame lavfi input on this host."""
    if not encoder_listed(vendor, video_codec):
        return False
    global_args, vf, codec_args = video_encode_args(
        vendor, speed=1.0, vaapi_device=vaapi_device, hw_decode=False,
        video_codec=video_codec, bit_depth=bit_depth,
    )
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"] + global_args + [
        "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.04:r=25",
        "-frames:v", "1",
    ]
    if vf:
        cmd += ["-vf", vf]
    cmd += codec_args + ["-f", "null", "-"]
    return run(cmd).returncode == 0


def probe_encoder_bit_depth(vendor, video_codec, vaapi_device="/dev/dri/renderD128"):
    """Returns 10 for HEVC when the encoder supports 10-bit (main10), else 8."""
    if video_codec != "hevc":
        return 8
    if vendor == "cpu":
        return 10 if probe_encoder("cpu", "hevc", vaapi_device, bit_depth=10) else 8
    if probe_encoder(vendor, "hevc", vaapi_device, bit_depth=10):
        return 10
    return 8


def resolve_encoder(requested, video_codec, vaapi_device="/dev/dri/renderD128"):
    if requested == "cpu":
        print(f"Using {'libx264' if video_codec == 'h264' else 'libx265'} (CPU) encoding.")
        return "cpu"

    order = {
        "auto": ("qsv", "vaapi", "nvenc"),
        "qsv": ("qsv", "vaapi"),
        "vaapi": ("vaapi",),
        "nvenc": ("nvenc",),
    }[requested]

    labels = {
        "qsv": f"Intel QSV ({video_codec}_qsv)",
        "vaapi": f"VAAPI ({video_codec}_vaapi)",
        "nvenc": f"NVIDIA NVENC ({video_codec}_nvenc)",
    }

    for idx, vendor in enumerate(order):
        # Probe 10-bit first for HEVC, falling back to 8-bit on older GPUs.
        ok = probe_encoder(vendor, video_codec, vaapi_device)
        if not ok and video_codec == "hevc":
            ok = probe_encoder(vendor, video_codec, vaapi_device, bit_depth=8)
        if ok:
            if idx == 0 and requested != "auto":
                print(f"Using {labels[vendor]} for hardware-accelerated encoding "
                      "(will auto-fallback on runtime failure).")
            elif requested == "auto":
                print(f"Auto-selected {labels[vendor]} (probed working on this host).")
            else:
                print(f"[!] {labels[requested]} unavailable on this host; using {labels[vendor]} instead.")
            return vendor
        if requested != "auto" and idx == 0:
            print(f"[!] {labels[vendor]} failed hardware probe on this host.")

    libx = "libx264" if video_codec == "h264" else "libx265"
    print(f"No working hardware encoder available on this host -- using {libx} (CPU).")
    return "cpu"


def audio_layout_filter(channels, channel_layout):
    if channel_layout in _SIDE_LAYOUT_FIX:
        return f"aformat=channel_layouts={_SIDE_LAYOUT_FIX[channel_layout]}"
    if not channel_layout or channel_layout == "unknown":
        layout = _CHANNELS_TO_SAFE_LAYOUT.get(channels)
        return f"aformat=channel_layouts={layout}" if layout else None
    if " " in channel_layout:
        return None
    return f"aformat=channel_layouts={channel_layout}"


def audio_bitrate_for_channels(channels):
    ch = channels if isinstance(channels, int) and channels > 0 else 2
    return f"{ch * 80}k"


def atempo_chain(speed):
    filters = []
    remaining = float(speed)
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5
    filters.append(f"atempo={remaining}")
    return ",".join(filters)


def compute_common_timescale(source_fps_frac, target_fps):
    """Smallest exact shared timescale for source and target frame periods, bounded by INT_MAX."""
    if not target_fps:
        return 1000000
    target_frac = target_fps_fraction(target_fps)
    tb = math.lcm(source_fps_frac.numerator, target_frac.numerator)
    if tb > _INT_MAX:
        tb = target_frac.numerator
    return tb


def _drain_stderr(stream, sink):
    try:
        for raw in stream:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                sink.append(line)
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _terminate_proc(proc):
    if proc is None:
        return
    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass


def _fmt_ass_time(secs):
    secs = max(0.0, float(secs))
    cs = int(round(secs * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def write_debug_overlay_ass(path, entries, width=1920, height=1080):
    """Writes a minimal top-left ASS overlay showing each segment's speed."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Speed,DejaVu Sans,36,&H00FFFFFF,&H00FFFFFF,&H99000000,&H99000000,"
        "1,0,0,0,100,100,0,0,3,8,0,7,14,14,14,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for start, end, text in entries:
        if end > start:
            lines.append(f"Dialogue: 0,{_fmt_ass_time(start)},{_fmt_ass_time(end)},Speed,,0,0,0,,{text}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def plan_segment_frame_counts(speed_segments, source_fps_frac, target_fps):
    """Computes exact `(in_frames, planned_out_frames, strategy, strategy_n)` per
    segment from frame-snapped `(start, end, speed_frac)` tuples."""
    if not speed_segments:
        return []
    offset_frames = round(speed_segments[0][0] * float(source_fps_frac))
    plan = []
    prev_end_f = 0
    for idx, (start, end, speed_frac) in enumerate(speed_segments):
        start_f = prev_end_f if idx > 0 else 0
        end_f = max(start_f, round(end * float(source_fps_frac)) - offset_frames)
        n_in = end_f - start_f
        strat, strat_n = resolve_frame_rate_strategy(source_fps_frac, speed_frac, target_fps)
        if strat == "duplicate":
            n_out = n_in * strat_n
        elif strat == "decimate":
            n_out = (n_in + strat_n - 1) // strat_n if n_in > 0 else 0
        else:
            n_out = n_in
        plan.append({
            "index": idx,
            "start": start,
            "end": end,
            "speed_frac": speed_frac,
            "in_frames": n_in,
            "planned_out_frames": n_out,
            "strategy": strat or "passthrough",
            "strategy_n": strat_n,
        })
        prev_end_f = end_f
    return plan


def stream_encode_video(
    input_path,
    out_video_path,
    speed_segments,
    source_fps_frac,
    target_frac,
    width,
    height,
    source_is_10bit=False,
    encoder_mode="cpu",
    vaapi_device="/dev/dri/renderD128",
    hw_decode=False,
    video_codec="hevc",
    crf=20,
    qsv_quality=20,
    vaapi_qp=20,
    nvenc_cq=20,
    color_meta=None,
    burn_srt_path=None,
    debug_ass_path=None,
    reaches_true_end=True,
    on_segment_done=None,
    on_progress=None,
):
    """Single-pass streaming video encoder:
      1. Sequential FFmpeg decode at exact source CFR -> raw NV12 / P010LE pipe.
      2. Exact integer Python frame counter drops/duplicates per segment (O(1) RAM: 1 frame buffer).
      3. Single continuous hardware/CPU encode with B-frames (-bf 3) and 10-bit HEVC -> MKV.
    Automatically falls back `hw_decode -> sw_decode -> vaapi -> cpu` on runtime failure.
    Returns `(actual_out_frames_per_seg, used_encoder_mode, used_bit_depth)`.
    """
    if not speed_segments:
        raise RuntimeError("No video segments to encode.")
    if width <= 0 or height <= 0:
        raise RuntimeError(f"Invalid video dimensions {width}x{height} for {input_path}")

    even_w = width + (width % 2)
    even_h = height + (height % 2)
    needs_pad = (even_w != width) or (even_h != height)
    pipe_pix_fmt = "p010le" if source_is_10bit else "nv12"
    frame_bytes = even_w * even_h * 3 if pipe_pix_fmt == "p010le" else (even_w * even_h * 3) // 2

    target_fps = float(target_frac)
    frame_plan = plan_segment_frame_counts(speed_segments, source_fps_frac, target_fps)
    seg_start_sec = speed_segments[0][0]
    seg_end_sec = speed_segments[-1][1]
    n_segments = len(frame_plan)
    total_planned_frames = max(1, sum(p["planned_out_frames"] for p in frame_plan))

    cur_mode = encoder_mode
    cur_hw_decode = hw_decode and cur_mode in ("qsv", "vaapi", "nvenc")
    cur_bit_depth = probe_encoder_bit_depth(cur_mode, video_codec, vaapi_device)

    while True:
        if _interrupted.is_set():
            raise RuntimeError("interrupted")

        if os.path.exists(out_video_path):
            try:
                os.unlink(out_video_path)
            except OSError:
                pass

        # Decoder command: sequential decode at exact source CFR so frame index k == k / source_fps.
        dec_cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
        if cur_hw_decode:
            dec_cmd += hwaccel_decode_args(cur_mode, vaapi_device=vaapi_device, output_hw_frames=False)
        if seg_start_sec > 0.001:
            dec_cmd += ["-ss", f"{seg_start_sec:.6f}"]
        if not reaches_true_end:
            dec_cmd += ["-t", f"{(seg_end_sec - seg_start_sec) + 1.0:.6f}"]
        dec_cmd += ["-i", input_path, "-map", "0:v:0", "-an", "-sn"]
        if needs_pad:
            dec_cmd += ["-vf", f"pad={even_w}:{even_h}"]
        dec_cmd += [
            "-fps_mode", "cfr",
            "-r", f"{source_fps_frac.numerator}/{source_fps_frac.denominator}",
            "-pix_fmt", pipe_pix_fmt,
            "-f", "rawvideo", "pipe:1",
        ]

        # Encoder command: single continuous pass from rawvideo pipe -> MKV.
        global_args, vf, codec_args = video_encode_args(
            cur_mode,
            speed=1.0,
            burn_srt_path=burn_srt_path,
            debug_ass_path=debug_ass_path,
            vaapi_device=vaapi_device,
            hw_decode=False,
            crf=crf,
            qsv_quality=qsv_quality,
            vaapi_qp=vaapi_qp,
            nvenc_cq=nvenc_cq,
            video_codec=video_codec,
            bit_depth=cur_bit_depth,
            source_is_10bit=source_is_10bit,
            color_meta=color_meta,
        )
        # Declare source color metadata on the rawvideo input too so FFmpeg knows
        # the pixels already match the output tags and does NOT auto-insert a
        # software swscale (auto_scale_0) round-trip after vpp_qsv.
        enc_cmd = (
            ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
            + global_args
            + [
                "-f", "rawvideo",
                "-pix_fmt", pipe_pix_fmt,
                "-s", f"{even_w}x{even_h}",
                "-r", f"{target_frac.numerator}/{target_frac.denominator}",
            ]
            + _color_meta_args(color_meta)
            + ["-i", "pipe:0"]
        )
        if vf:
            enc_cmd += ["-vf", vf]
        enc_cmd += codec_args + ["-f", "matroska", out_video_path]

        dec_err = deque(maxlen=200)
        enc_err = deque(maxlen=200)
        dec = subprocess.Popen(dec_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        register_proc(dec)
        register_proc(enc)
        t_dec = threading.Thread(target=_drain_stderr, args=(dec.stderr, dec_err), daemon=True)
        t_enc = threading.Thread(target=_drain_stderr, args=(enc.stderr, enc_err), daemon=True)
        t_dec.start()
        t_enc.start()

        actual_out = [0] * n_segments
        buf = bytearray(frame_bytes)
        mv = memoryview(buf)
        dec_stdout = dec.stdout
        enc_stdin = enc.stdin

        def _read_one_frame():
            got = 0
            while got < frame_bytes:
                n = dec_stdout.readinto(mv[got:])
                if not n:
                    return False
                got += n
            return True

        pipe_error = None
        eof_early = False
        stopped_dec_early = False
        frames_emitted_total = 0
        import time as _time
        last_prog_ts = _time.monotonic()
        try:
            for seg_idx, item in enumerate(frame_plan):
                if _interrupted.is_set():
                    raise RuntimeError("interrupted")
                is_last_true = (seg_idx == n_segments - 1) and reaches_true_end
                n_in = item["in_frames"]
                strat = item["strategy"]
                strat_n = item["strategy_n"]
                out_count = 0

                if not eof_early:
                    k = 0
                    while is_last_true or k < n_in:
                        if _interrupted.is_set():
                            raise RuntimeError("interrupted")
                        if not _read_one_frame():
                            eof_early = True
                            break
                        if strat == "passthrough":
                            enc_stdin.write(mv)
                            out_count += 1
                            frames_emitted_total += 1
                        elif strat == "duplicate":
                            for _ in range(strat_n):
                                enc_stdin.write(mv)
                            out_count += strat_n
                            frames_emitted_total += strat_n
                        elif strat == "decimate":
                            if k % strat_n == 0:
                                enc_stdin.write(mv)
                                out_count += 1
                                frames_emitted_total += 1
                        k += 1
                        if on_progress is not None and (k & 63) == 0:
                            now_ts = _time.monotonic()
                            if now_ts - last_prog_ts >= 1.0:
                                last_prog_ts = now_ts
                                on_progress(seg_idx, n_segments, frames_emitted_total, total_planned_frames)

                actual_out[seg_idx] = out_count
                if eof_early and frames_emitted_total == 0:
                    break
                if on_segment_done is not None:
                    on_segment_done(seg_idx, n_segments, out_count, item, frames_emitted_total, total_planned_frames)

            if not reaches_true_end and not eof_early:
                stopped_dec_early = True
        except (BrokenPipeError, OSError) as e:
            pipe_error = e
        finally:
            try:
                if enc_stdin and not enc_stdin.closed:
                    enc_stdin.close()
            except OSError:
                pass
            try:
                if dec_stdout and not dec_stdout.closed:
                    dec_stdout.close()
            except OSError:
                pass

            if _interrupted.is_set() or pipe_error is not None:
                _terminate_proc(dec)
                _terminate_proc(enc)
            else:
                if stopped_dec_early:
                    _terminate_proc(dec)
                else:
                    dec.wait()
                enc.wait()

            t_dec.join(timeout=2)
            t_enc.join(timeout=2)
            unregister_proc(dec)
            unregister_proc(enc)

        if _interrupted.is_set():
            raise RuntimeError("interrupted")

        dec_failed = (dec.returncode != 0) and not stopped_dec_early
        enc_failed = enc.returncode != 0 or pipe_error is not None
        total_out_frames = sum(actual_out)

        if not dec_failed and not enc_failed and total_out_frames > 0:
            return actual_out, cur_mode, cur_bit_depth

        err_msg = (
            f"dec(rc={dec.returncode}): {' | '.join(list(dec_err)[-5:])}; "
            f"enc(rc={enc.returncode}): {' | '.join(list(enc_err)[-5:])}"
        )
        if pipe_error is not None:
            err_msg += f"; pipe: {pipe_error}"

        # Hardware fallback chain: hw_decode -> sw_decode -> vaapi -> cpu
        if cur_hw_decode:
            print(f"  [!] {video_codec}_{cur_mode} (hw_decode) failed, retrying with software decode: {err_msg[-240:]}")
            cur_hw_decode = False
            continue
        if cur_mode in ("qsv", "vaapi", "nvenc"):
            next_mode = _fallback_encoder_mode(cur_mode, video_codec)
            hint = {
                "qsv": "Check Intel media driver / oneVPL runtime / /dev/dri access if this recurs.",
                "vaapi": "Check the VAAPI driver / /dev/dri access if this recurs.",
                "nvenc": "Check NVIDIA Container Toolkit / host driver if this recurs.",
            }[cur_mode]
            print(f"  [!] {video_codec}_{cur_mode} failed at runtime, retrying with {next_mode}: {err_msg[-240:]}")
            warn_once(cur_mode, f"      ({hint})")
            cur_mode = next_mode
            cur_hw_decode = False
            cur_bit_depth = probe_encoder_bit_depth(cur_mode, video_codec, vaapi_device)
            continue

        raise RuntimeError(f"Single-pass video encode failed: {err_msg}")


def _pump_exact_bytes(src_stream, dst_stream, n_bytes, drain_to_eof=False, max_extra_bytes=0):
    """Pumps up to `n_bytes` (or until EOF when `drain_to_eof=True`) in 64 KB
    chunks from `src_stream` into `dst_stream`. Returns `(bytes_written, hit_eof)`."""
    written = 0
    limit = (n_bytes + max_extra_bytes) if drain_to_eof else n_bytes
    hit_eof = False
    while drain_to_eof or written < limit:
        want = _PCM_CHUNK_BYTES if drain_to_eof else min(_PCM_CHUNK_BYTES, limit - written)
        if drain_to_eof and max_extra_bytes > 0 and written >= limit:
            break
        chunk = src_stream.read(want)
        if not chunk:
            hit_eof = True
            break
        try:
            dst_stream.write(chunk)
        except (BrokenPipeError, OSError):
            break
        written += len(chunk)
    return written, hit_eof


def _discard_bytes(src_stream, n_bytes):
    rem = n_bytes
    while rem > 0:
        chunk = src_stream.read(min(_PCM_CHUNK_BYTES, rem))
        if not chunk:
            return True
        rem -= len(chunk)
    return False


def _write_silence(dst_stream, n_bytes):
    if n_bytes <= 0:
        return
    zero_block = bytes(min(_PCM_CHUNK_BYTES, n_bytes))
    rem = n_bytes
    while rem > 0:
        if rem >= len(zero_block):
            dst_stream.write(zero_block)
            rem -= len(zero_block)
        else:
            dst_stream.write(zero_block[:rem])
            rem = 0


def stream_encode_audio(
    input_path,
    out_audio_path,
    audio_stream_index,
    channels,
    sample_rate,
    surround_fix,
    audio_lang,
    speed_segments,
    actual_out_frames,
    target_frac,
    reaches_true_end=True,
    on_progress=None,
):
    """O(1)-RAM streaming audio pipeline:
      1. Single sequential decode of the source audio track -> raw s24le PCM.
      2. Per-segment streaming `atempo` + 5 ms boundary fades + exact `apad`/`atrim`
         matched to `actual_out_frames` cumulative sample boundaries (zero drift).
      3. Single continuous AAC encoder -> `out_audio_path` (.mka).
    Uses zero intermediate `.wav` files and ~20 MB RAM regardless of movie length.
    """
    ch = channels if isinstance(channels, int) and channels > 0 else 2
    sr = int(sample_rate) if sample_rate and int(sample_rate) > 0 else 48000
    bytes_per_sample = ch * 3  # pcm_s24le = 3 bytes per channel
    seg_start_sec = speed_segments[0][0]
    n_segments = len(speed_segments)

    # Exact input sample intervals (relative to seg_start_sec)
    in_bounds = [0]
    for _, end, _ in speed_segments:
        in_bounds.append(max(in_bounds[-1], round((end - seg_start_sec) * sr)))

    # Exact cumulative output sample intervals derived from actual emitted video frames
    out_bounds = [0]
    cum_frames = 0
    for n_out in actual_out_frames:
        cum_frames += n_out
        out_bounds.append(round(Fraction(cum_frames) / target_frac * sr))

    fade_default = round(sr * 0.005)
    bitrate = audio_bitrate_for_channels(ch)
    enc_layout = surround_fix or audio_layout_filter(ch, "")

    dec_cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    if seg_start_sec > 0.001:
        dec_cmd += ["-ss", f"{seg_start_sec:.6f}"]
    dec_cmd += ["-i", input_path, "-map", f"0:{audio_stream_index}", "-vn", "-sn"]
    if surround_fix:
        dec_cmd += ["-af", surround_fix]
    dec_cmd += ["-ac", str(ch), "-ar", str(sr), "-c:a", "pcm_s24le", "-f", "s24le", "pipe:1"]

    enc_cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "s24le", "-ar", str(sr), "-ac", str(ch), "-i", "pipe:0",
    ]
    if enc_layout:
        enc_cmd += ["-af", enc_layout]
    enc_cmd += [
        "-c:a", "aac", "-b:a", bitrate,
        "-metadata:s:a:0", f"language={audio_lang or 'und'}",
        "-f", "matroska", out_audio_path,
    ]

    dec_err = deque(maxlen=100)
    enc_err = deque(maxlen=100)
    dec = subprocess.Popen(dec_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    register_proc(dec)
    register_proc(enc)
    t_dec = threading.Thread(target=_drain_stderr, args=(dec.stderr, dec_err), daemon=True)
    t_enc = threading.Thread(target=_drain_stderr, args=(enc.stderr, enc_err), daemon=True)
    t_dec.start()
    t_enc.start()

    dec_eof = False
    try:
        for i, (_, _, speed_frac) in enumerate(speed_segments):
            if _interrupted.is_set():
                raise RuntimeError("interrupted")
            n_in_samples = in_bounds[i + 1] - in_bounds[i]
            target_samples = out_bounds[i + 1] - out_bounds[i]
            in_bytes = n_in_samples * bytes_per_sample
            out_bytes = target_samples * bytes_per_sample

            if target_samples <= 0:
                if not dec_eof and in_bytes > 0:
                    dec_eof = _discard_bytes(dec.stdout, in_bytes)
                continue

            if dec_eof or (n_in_samples <= 0 and not (i == n_segments - 1 and reaches_true_end)):
                _write_silence(enc.stdin, out_bytes)
                if on_progress is not None:
                    on_progress(i + 1, n_segments)
                continue

            fade = min(fade_default, target_samples // 2)
            af_parts = [atempo_chain(speed_frac)]
            if fade > 0:
                af_parts.append(f"afade=t=in:ss=0:ns={fade}")
            af_parts.append(f"apad=whole_len={target_samples}")
            af_parts.append(f"atrim=end_sample={target_samples}")
            if fade > 0:
                af_parts.append(f"afade=t=out:ss={target_samples - fade}:ns={fade}")

            seg_cmd = [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-f", "s24le", "-ar", str(sr), "-ac", str(ch), "-i", "pipe:0",
                "-af", ",".join(af_parts),
                "-f", "s24le", "pipe:1",
            ]
            seg_proc = subprocess.Popen(
                seg_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            register_proc(seg_proc)
            seg_err = deque(maxlen=40)
            t_seg_err = threading.Thread(target=_drain_stderr, args=(seg_proc.stderr, seg_err), daemon=True)
            t_seg_err.start()

            is_last_true = (i == n_segments - 1) and reaches_true_end
            writer_eof = [False]

            def _feed_seg():
                try:
                    _, hit_eof = _pump_exact_bytes(
                        dec.stdout,
                        seg_proc.stdin,
                        in_bytes,
                        drain_to_eof=is_last_true,
                        max_extra_bytes=sr * 10 * bytes_per_sample,
                    )
                    writer_eof[0] = hit_eof
                finally:
                    try:
                        seg_proc.stdin.close()
                    except OSError:
                        pass

            feeder = threading.Thread(target=_feed_seg, daemon=True)
            feeder.start()

            emitted = 0
            try:
                while emitted < out_bytes:
                    chunk = seg_proc.stdout.read(min(_PCM_CHUNK_BYTES, out_bytes - emitted))
                    if not chunk:
                        break
                    enc.stdin.write(chunk)
                    emitted += len(chunk)
                # Drain any trailing bytes so seg_proc exits cleanly
                while seg_proc.stdout.read(_PCM_CHUNK_BYTES):
                    pass
            finally:
                try:
                    seg_proc.stdout.close()
                except OSError:
                    pass
                feeder.join()
                seg_proc.wait()
                t_seg_err.join(timeout=1)
                unregister_proc(seg_proc)

            dec_eof = dec_eof or writer_eof[0]
            if seg_proc.returncode != 0 and not _interrupted.is_set():
                raise RuntimeError(
                    f"Audio segment {i+1}/{n_segments} filter failed: {' | '.join(seg_err)}"
                )
            if emitted < out_bytes:
                _write_silence(enc.stdin, out_bytes - emitted)

            if on_progress is not None:
                on_progress(i + 1, n_segments)
    finally:
        try:
            if enc.stdin and not enc.stdin.closed:
                enc.stdin.close()
        except OSError:
            pass
        try:
            if dec.stdout and not dec.stdout.closed:
                dec.stdout.close()
        except OSError:
            pass
        _terminate_proc(dec)
        enc.wait()
        t_dec.join(timeout=2)
        t_enc.join(timeout=2)
        unregister_proc(dec)
        unregister_proc(enc)

    if _interrupted.is_set():
        raise RuntimeError("interrupted")
    if enc.returncode != 0:
        raise RuntimeError(f"Audio AAC encode failed (rc={enc.returncode}): {' | '.join(enc_err)}")


def encode_uniform_light(
    input_path,
    out_path,
    speed_frac,
    encoder_mode="cpu",
    vaapi_device="/dev/dri/renderD128",
    audio_stream_index=None,
    audio_channels=None,
    audio_lang=None,
    hw_decode=False,
    surround_fix=None,
    crf=20,
    qsv_quality=20,
    vaapi_qp=20,
    nvenc_cq=20,
    video_codec="hevc",
    source_is_10bit=False,
    color_meta=None,
):
    """Single-pass uniform speed encode for --speed light (no segmentation needed).
    Automatically falls back `hw_decode -> sw_decode -> vaapi -> cpu` on failure.
    Returns `(used_encoder_mode, used_bit_depth)`."""
    cur_mode = encoder_mode
    cur_hw_decode = hw_decode and cur_mode in ("qsv", "vaapi", "nvenc")
    cur_bit_depth = probe_encoder_bit_depth(cur_mode, video_codec, vaapi_device)

    while True:
        if _interrupted.is_set():
            raise RuntimeError("interrupted")

        global_args, vf, codec_args = video_encode_args(
            cur_mode,
            speed=speed_frac,
            vaapi_device=vaapi_device,
            hw_decode=False,
            crf=crf,
            qsv_quality=qsv_quality,
            vaapi_qp=vaapi_qp,
            nvenc_cq=nvenc_cq,
            video_codec=video_codec,
            bit_depth=cur_bit_depth,
            source_is_10bit=source_is_10bit,
            color_meta=color_meta,
        )
        # Use VAAPI hardware decode on Intel so decoded frames download cleanly to
        # system RAM before QSV upload/vpp_qsv (avoids QSV auto_scale mismatch).
        decode_args = []
        if cur_hw_decode:
            if cur_mode == "qsv":
                decode_args = ["-init_hw_device", f"vaapi=va:{vaapi_device}",
                               "-hwaccel", "vaapi", "-hwaccel_device", "va"]
            elif cur_mode == "vaapi":
                decode_args = ["-hwaccel", "vaapi", "-hwaccel_device", "va"]
            elif cur_mode == "nvenc":
                decode_args = ["-hwaccel", "cuda"]

        cmd = ["ffmpeg", "-nostdin", "-y"] + global_args + decode_args + ["-i", input_path, "-map", "0:v:0"]
        if audio_stream_index is not None:
            cmd += ["-map", f"0:{audio_stream_index}"]
        if vf:
            cmd += ["-vf", vf]
        cmd += ["-fps_mode", "passthrough"] + codec_args
        if audio_stream_index is not None:
            af_parts = ([surround_fix] if surround_fix else []) + [atempo_chain(speed_frac)]
            cmd += [
                "-af", ",".join(af_parts),
                "-c:a", "aac", "-b:a", audio_bitrate_for_channels(audio_channels),
                "-metadata:s:a:0", f"language={audio_lang or 'und'}",
            ]
        out_ext = os.path.splitext(out_path)[1].lower()
        if out_ext == ".mkv":
            cmd += ["-f", "matroska"]
        elif out_ext in (".mp4", ".mov", ".m4v"):
            cmd += ["-f", "mp4"]
        cmd += [out_path]

        r = run(cmd)
        if r.returncode == 0:
            return cur_mode, cur_bit_depth
        if _interrupted.is_set():
            raise RuntimeError("interrupted")

        tail_msg = ((r.stderr or "").strip().splitlines() or ["(no stderr)"])[-1]
        if cur_hw_decode:
            print(f"  [!] {video_codec}_{cur_mode} (hw_decode) failed, retrying with software decode: {tail_msg}")
            cur_hw_decode = False
            continue
        if cur_mode in ("qsv", "vaapi", "nvenc"):
            next_mode = _fallback_encoder_mode(cur_mode, video_codec)
            print(f"  [!] {video_codec}_{cur_mode} failed, retrying with {next_mode}: {tail_msg}")
            cur_mode = next_mode
            cur_hw_decode = False
            cur_bit_depth = probe_encoder_bit_depth(cur_mode, video_codec, vaapi_device)
            continue
        raise RuntimeError(f"Light-mode encode failed:\n{(r.stderr or '')[-2500:]}")
