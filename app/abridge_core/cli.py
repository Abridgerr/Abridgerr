"""CLI entry point for abridge.py."""

import argparse
import os
import shutil
import signal
import sys
from pathlib import Path

from .encode import resolve_encoder
from .pipeline import process_one, process_one_light_mode
from .probe import describe_audio_track, describe_track, probe_media
from .runner import EventWriter, _interrupted, cleanup_stale_tempdirs, kill_active_procs, run
from .timeline import build_abridged_output_path


def build_parser():
    ap = argparse.ArgumentParser(
        description="Speeds up non-dialog parts of a video while keeping dialog gentle, and resyncs subtitles.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("input", help="Input video file, or a directory for batch mode (processes every .mkv file in it)")
    ap.add_argument("output", help="Output directory (or output file when using --extract-raw)")
    ap.add_argument("--extract-raw", default=None, metavar="START:DURATION",
                    help="Extract a lossless stream-copy clip covering START..START+DURATION seconds and exit.")
    ap.add_argument("--speed", choices=["light", "medium", "heavy"], default="heavy",
                    help="Abridging profile: light (uniform dialog pace), medium, or heavy (default).")
    ap.add_argument("--sub-track", type=int, default=None,
                    help="Index (as shown by --list-subs) of an embedded subtitle track to use.")
    ap.add_argument("--list-subs", action="store_true",
                    help="List embedded subtitle tracks in the input and exit (single-file mode only).")
    ap.add_argument("--pad", type=float, default=0.5,
                    help="Padding (sec) added around each subtitle so words aren't clipped (default 0.5).")
    ap.add_argument("--min-nondialog-duration", type=float, default=2.0,
                    help="Minimum duration (sec) for a non-dialog segment; shorter gaps merge into dialog (default 2.0).")
    ap.add_argument("--no-cross-lang-dialog-detection", action="store_true",
                    help="Skip extracting one alternate-language track to recover on-screen signage/title cards.")
    ap.add_argument("--embed-subs", action="store_true",
                    help="Mux resynced subtitles into the output container as a soft subtitle track.")
    ap.add_argument("--burn-subs", action="store_true",
                    help="Burn subtitles into video frames during segment encoding.")
    ap.add_argument("--audio-track", type=int, default=None,
                    help="Index (as shown by --list-audio) of the audio track to use.")
    ap.add_argument("--list-audio", action="store_true",
                    help="List audio tracks in the input and exit (single-file mode only).")
    ap.add_argument("--lang", default=None,
                    help="Language code (e.g. 'eng', 'spa', 'en', 'es') to auto-select audio and subtitle tracks.")
    ap.add_argument("--video-codec", choices=["h264", "hevc"], default="hevc",
                    help="Output video codec (default hevc, 10-bit Main 10 when supported).")
    ap.add_argument("--encoder", choices=["auto", "qsv", "vaapi", "nvenc", "cpu"], default="auto",
                    help="Video encoder vendor: auto (qsv -> vaapi -> nvenc -> cpu), qsv, vaapi, nvenc, or cpu.")
    ap.add_argument("--vaapi-device", default="/dev/dri/renderD128",
                    help="VAAPI render device path (default /dev/dri/renderD128).")
    ap.add_argument("--jobs", type=int, default=4,
                    help="Legacy option retained for CLI compatibility (encoding runs in a single continuous pass).")
    ap.add_argument("--no-hw-decode", action="store_true",
                    help="Force software decode while keeping hardware encode.")
    ap.add_argument("--crf", type=int, default=20, help="[CPU: libx264/libx265] CRF quality (default 20).")
    ap.add_argument("--qsv-quality", type=int, default=20, help="[QSV] global_quality (default 20).")
    ap.add_argument("--vaapi-qp", type=int, default=20, help="[VAAPI] qp (default 20).")
    ap.add_argument("--nvenc-cq", type=int, default=20, help="[NVENC] -rc vbr -cq target (default 20).")
    ap.add_argument("--dump-segments", nargs="?", const="", default=None, metavar="DIR",
                    help="Copy pre-concat segment files to DIR for standalone inspection.")
    ap.add_argument("--debug-speed-overlay", action="store_true",
                    help="Burn assigned speed multiplier into the top-left corner of each segment.")
    ap.add_argument("--debug-speed-subtitle", action="store_true",
                    help="Embed a soft subtitle track showing each segment's index, kind, and speed.")
    ap.add_argument("--debug-segments", default=None, metavar="N|LO-HI",
                    help="Process only a slice of segments (count N from middle, or inclusive LO-HI range).")
    ap.add_argument("--temp-dir", default=None, metavar="DIR",
                    help="Directory for intermediate segment/audio scratch files (defaults to system temp dir).")
    ap.add_argument("--events-file", default=None, metavar="PATH",
                    help="Optional JSON-Lines file for structured progress, summary, and error events.")
    ap.add_argument("--keep-temp", action="store_true",
                    help="Keep temporary working directory after completion.")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)

    def _on_sigterm(signum, frame):
        _interrupted.set()
        kill_active_procs()
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _on_sigterm)

    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        sys.exit("ffmpeg/ffprobe not found on PATH.")
    if not os.path.exists(args.input):
        sys.exit(f"Input not found: {args.input}")

    if args.extract_raw:
        try:
            start_str, dur_str = args.extract_raw.split(":", 1)
            start, dur = float(start_str), float(dur_str)
        except ValueError:
            sys.exit(f"--extract-raw expects START:DURATION (e.g. 400:5), got {args.extract_raw!r}")
        cmd = ["ffmpeg", "-nostdin", "-y", "-ss", str(start), "-t", str(dur),
               "-i", args.input, "-c", "copy", args.output]
        print(f"Extracting {dur}s from {start}s (lossless stream copy, no filtering)...")
        r = run(cmd)
        if r.returncode != 0:
            sys.exit(f"Extraction failed:\n{r.stderr[-2000:]}")
        print(f"Wrote {args.output}")
        return

    cleanup_stale_tempdirs(args.temp_dir)
    events = EventWriter(args.events_file)
    batch_mode = os.path.isdir(args.input)

    if batch_mode:
        if args.list_subs or args.list_audio:
            sys.exit("--list-subs/--list-audio need a single input file, not a directory.")
        if os.path.exists(args.output) and not os.path.isdir(args.output):
            sys.exit(f"{args.output} exists and is not a directory (input is a directory, so output must be too).")
        os.makedirs(args.output, exist_ok=True)

        input_files = sorted(p for p in Path(args.input).glob("**/*.mkv") if p.suffix.lower() == ".mkv")
        if not input_files:
            sys.exit(f"No .mkv files found in {args.input} (recursively). "
                     "(Only .mkv inputs are supported in batch mode.)")

        print(f"Batch mode: found {len(input_files)} .mkv file(s) in {args.input} (including subfolders)")
        encoder_mode = resolve_encoder(args.encoder, args.video_codec, args.vaapi_device)
        vaapi_device = args.vaapi_device

        results = []
        for i, in_path in enumerate(input_files, 1):
            rel_dir = in_path.parent.relative_to(args.input)
            out_dir = os.path.join(args.output, rel_dir) if str(rel_dir) != "." else args.output
            os.makedirs(out_dir, exist_ok=True)
            print("")
            print(f"##### [{i}/{len(input_files)}] {in_path.name} #####")
            try:
                media = probe_media(str(in_path))
                out_path = build_abridged_output_path(
                    str(in_path), out_dir, args.speed,
                    source_fps_frac=media.video_fps_frac, video_codec=args.video_codec,
                )
            except Exception as e:
                print(f"  [!] Couldn't probe {in_path.name} to build output filename, skipping: {e}")
                results.append((in_path.name, False, False))
                continue
            if os.path.exists(out_path):
                print(f"  Output already exists at {out_path} -- skipping.")
                results.append((in_path.name, True, True))
                continue
            fn = process_one_light_mode if args.speed == "light" else process_one
            ok = fn(str(in_path), out_path, args, encoder_mode, vaapi_device, events=events, media=media)
            results.append((in_path.name, ok, False))

        print("")
        print("=== Batch complete ===")
        for name, ok, skipped in results:
            status = "SKIP" if skipped else ("OK  " if ok else "FAIL")
            print(f"  {status}  {name}")
        failed = sum(1 for _, ok, skipped in results if not ok and not skipped)
        if failed:
            print(f"{failed}/{len(results)} file(s) failed -- see errors above.")
        return

    if args.list_subs:
        tracks = probe_media(args.input).subtitle_tracks
        if not tracks:
            print("No subtitle tracks found in the input.")
        else:
            print(f"Subtitle tracks in {args.input}:")
            for i, t in enumerate(tracks):
                print(describe_track(i, t))
        return

    if args.list_audio:
        tracks = probe_media(args.input).audio_tracks
        if not tracks:
            print("No audio tracks found in the input.")
        else:
            print(f"Audio tracks in {args.input}:")
            for i, t in enumerate(tracks):
                print(describe_audio_track(i, t))
        return

    if os.path.exists(args.output) and not os.path.isdir(args.output):
        sys.exit(f"{args.output} exists and is not a directory -- output is always a destination folder now, "
                 f"not a specific filename.")
    os.makedirs(args.output, exist_ok=True)

    media = probe_media(args.input)
    encoder_mode = resolve_encoder(args.encoder, args.video_codec, args.vaapi_device)
    vaapi_device = args.vaapi_device
    output_path = build_abridged_output_path(
        args.input, args.output, args.speed,
        source_fps_frac=media.video_fps_frac, video_codec=args.video_codec,
    )
    print(f"Output: {output_path}")
    if os.path.exists(output_path):
        print(f"Output already exists at {output_path} -- skipping (delete it first to re-process).")
        events.emit("completed", output_path=output_path, summary="")
        return

    fn = process_one_light_mode if args.speed == "light" else process_one
    if not fn(args.input, output_path, args, encoder_mode, vaapi_device, events=events, media=media):
        sys.exit(1)
