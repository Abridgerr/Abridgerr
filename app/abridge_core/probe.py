"""Single-call media probing via ffprobe, plus audio/subtitle track inspection and selection."""

import json
import re
import sys
from dataclasses import dataclass, field
from fractions import Fraction

from .runner import run

TEXT_SUB_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}

# Source codecs whose Intel QSV/VAAPI hardware decoder is known-unreliable
# (e.g. vc1_qsv fails decode on every segment while software decode + QSV encode works cleanly).
_HW_DECODE_UNRELIABLE_CODECS = {"vc1"}

_HI_TITLE_RE = re.compile(r"\b(SDH|CC|HI)\b|hearing[\s-]?impaired", re.IGNORECASE)
_FORCED_TITLE_RE = re.compile(r"\bforced\b", re.IGNORECASE)
_COMMENTARY_TITLE_RE = re.compile(r"\bcommentary\b", re.IGNORECASE)


@dataclass
class MediaInfo:
    duration: float
    video_fps_frac: Fraction
    video_codec: str = ""
    width: int = 0
    height: int = 0
    pix_fmt: str = ""
    color_space: str = ""
    color_primaries: str = ""
    color_transfer: str = ""
    color_range: str = ""
    audio_tracks: list = field(default_factory=list)
    subtitle_tracks: list = field(default_factory=list)

    @property
    def video_fps(self):
        return float(self.video_fps_frac)

    @property
    def is_10bit(self):
        pf = (self.pix_fmt or "").lower()
        return any(tok in pf for tok in ("10le", "10be", "p010", "12le", "12be", "p012"))


def _int_tag(tags, name):
    # mkvmerge writes e.g. NUMBER_OF_FRAMES or NUMBER_OF_FRAMES-eng
    for key, value in tags.items():
        if key == name or key.startswith(name + "-"):
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
    return None


def _parse_fps_fraction(stream):
    parsed = {}
    for key in ("r_frame_rate", "avg_frame_rate"):
        val = stream.get(key, "0/0")
        if "/" in val:
            num, den = val.split("/")
            try:
                num, den = int(num), int(den)
            except ValueError:
                continue
            if den > 0 and num > 0:
                parsed[key] = Fraction(num, den)
    r_fps = parsed.get("r_frame_rate")
    avg_fps = parsed.get("avg_frame_rate")
    # Matroska VFR streams often report r_frame_rate=1000/1; prefer avg_frame_rate
    # when r_frame_rate is implausibly high.
    if r_fps is not None and (r_fps <= 240 or avg_fps is None or avg_fps > 240):
        return r_fps
    if avg_fps is not None:
        return avg_fps
    return Fraction(30, 1)


def is_commentary_track(t):
    """Whether an audio or subtitle track is a commentary track (ffprobe's
    disposition.comment flag or 'commentary' in the title)."""
    return bool(t.get("comment")) or (bool(t.get("title")) and bool(_COMMENTARY_TITLE_RE.search(t["title"])))


def is_forced_track_title(title):
    return bool(title) and bool(_FORCED_TITLE_RE.search(title))


def is_hi_track_title(title):
    return bool(title) and bool(_HI_TITLE_RE.search(title))


def is_forced_track(t):
    """True if either disposition.forced is set OR the title says 'forced'."""
    return bool(t.get("forced")) or is_forced_track_title(t.get("title"))


def subtitle_priority_tier(t):
    """Lower is preferred: PGS non-HI (1) < PGS HI (2) < text non-HI (3) < text HI (4)."""
    is_hi = is_hi_track_title(t["title"])
    if not t["is_text"]:
        return 2 if is_hi else 1
    return 4 if is_hi else 3


def subtitle_line_count(t):
    """Comparable line count across text (1 event/line) and bitmap/PGS (2 events/line)."""
    if t.get("events") is None:
        return None
    return t["events"] if t["is_text"] else t["events"] / 2


def probe_media(path):
    """Probes duration, primary video stream fps/codec, audio tracks, and subtitle
    tracks in a single ffprobe invocation."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries",
        "format=duration:stream=index,codec_type,codec_name,width,height,pix_fmt,"
        "color_space,color_primaries,color_transfer,color_range,"
        "channels,channel_layout,sample_rate,"
        "r_frame_rate,avg_frame_rate:stream_disposition:stream_tags",
        "-of", "json", path,
    ]
    r = run(cmd, capture=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}:\n{(r.stderr or '')[-1500:]}")
    data = json.loads(r.stdout)

    fmt = data.get("format") or {}
    dur_raw = fmt.get("duration")
    if dur_raw in (None, "", "N/A"):
        raise ValueError(f"ffprobe reported no duration for {path}")
    duration = float(dur_raw)

    video_fps_frac = Fraction(30, 1)
    video_codec = ""
    width = 0
    height = 0
    pix_fmt = ""
    color_space = ""
    color_primaries = ""
    color_transfer = ""
    color_range = ""
    saw_video = False
    audio_tracks = []
    subtitle_tracks = []

    for s in data.get("streams", []):
        ctype = s.get("codec_type")
        tags = s.get("tags", {}) or {}
        disposition = s.get("disposition", {}) or {}
        if ctype == "video" and not saw_video and not disposition.get("attached_pic"):
            saw_video = True
            video_fps_frac = _parse_fps_fraction(s)
            video_codec = (s.get("codec_name") or "").lower()
            try:
                width = int(s.get("width") or 0)
                height = int(s.get("height") or 0)
            except (TypeError, ValueError):
                width, height = 0, 0
            pix_fmt = (s.get("pix_fmt") or "").lower()
            color_space = (s.get("color_space") or "").lower()
            color_primaries = (s.get("color_primaries") or "").lower()
            color_transfer = (s.get("color_transfer") or "").lower()
            color_range = (s.get("color_range") or "").lower()
        elif ctype == "audio":
            sr_raw = s.get("sample_rate")
            try:
                sr_val = int(sr_raw) if sr_raw else 48000
            except (TypeError, ValueError):
                sr_val = 48000
            track = {
                "abs_index": s["index"],
                "codec_name": s.get("codec_name", "?"),
                "channels": s.get("channels", "?"),
                "channel_layout": s.get("channel_layout", ""),
                "sample_rate": sr_val,
                "lang": tags.get("language", "und"),
                "title": tags.get("title", ""),
                "comment": bool(disposition.get("comment", 0)),
            }
            if not is_commentary_track(track):
                audio_tracks.append(track)
        elif ctype == "subtitle":
            track = {
                "abs_index": s["index"],
                "codec_name": s.get("codec_name", "?"),
                "lang": tags.get("language", "und"),
                "title": tags.get("title", ""),
                "is_text": s.get("codec_name", "").lower() in TEXT_SUB_CODECS,
                "forced": bool(disposition.get("forced", 0)),
                "comment": bool(disposition.get("comment", 0)),
                "events": _int_tag(tags, "NUMBER_OF_FRAMES"),
            }
            if not is_commentary_track(track):
                subtitle_tracks.append(track)

    return MediaInfo(
        duration=duration,
        video_fps_frac=video_fps_frac,
        video_codec=video_codec,
        width=width,
        height=height,
        pix_fmt=pix_fmt,
        color_space=color_space,
        color_primaries=color_primaries,
        color_transfer=color_transfer,
        color_range=color_range,
        audio_tracks=audio_tracks,
        subtitle_tracks=subtitle_tracks,
    )


def get_duration(path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", path,
    ]
    r = run(cmd, capture=True)
    return float(r.stdout.strip())


def get_source_video_fps_fraction(path):
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=r_frame_rate,avg_frame_rate",
        "-of", "json", path,
    ]
    r = run(cmd, capture=True)
    try:
        streams = json.loads(r.stdout).get("streams", [])
        if streams:
            return _parse_fps_fraction(streams[0])
    except Exception:
        pass
    return Fraction(30, 1)


def get_source_video_fps(path):
    return float(get_source_video_fps_fraction(path))


def get_source_video_codec(path):
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=noprint_wrappers=1:nokey=1", path,
    ]
    r = run(cmd, capture=True)
    return r.stdout.strip().lower()


def list_subtitle_tracks(path):
    return probe_media(path).subtitle_tracks


def list_audio_tracks(path):
    return probe_media(path).audio_tracks


def count_subtitle_events(path, tracks, events=None):
    """Fallback for files without statistics tags: count each subtitle
    stream's packets directly (one read through the file)."""
    print("Counting subtitle lines per track (reads through the whole file)...")
    if events is not None:
        events.emit("phase", phase="counting_subs")
    r = run(["ffprobe", "-v", "error", "-select_streams", "s", "-count_packets",
             "-show_entries", "stream=index,nb_read_packets", "-of", "json", path], capture=True)
    try:
        counts = {s["index"]: int(s["nb_read_packets"]) for s in json.loads(r.stdout).get("streams", [])
                  if s.get("nb_read_packets") not in (None, "N/A")}
    except (json.JSONDecodeError, ValueError):
        return
    for t in tracks:
        if t["events"] is None:
            t["events"] = counts.get(t["abs_index"])


def describe_track(i, t):
    bits = f"lang={t['lang']}"
    if t["title"]:
        bits += f' title="{t["title"]}"'
    bits += f" codec={t['codec_name']}"
    if is_forced_track(t):
        bits += "  [FORCED]"
    if not t["is_text"]:
        bits += "  (bitmap/image subtitle -- can't auto-extract to text)"
    return f"  [{i}] {bits}"


def describe_audio_track(i, t):
    bits = f"lang={t['lang']}"
    if t["title"]:
        bits += f' title="{t["title"]}"'
    bits += f" codec={t['codec_name']} channels={t['channels']}"
    if t.get("channel_layout"):
        bits += f" layout={t['channel_layout']}"
    return f"  [{i}] {bits}"


def audio_sample_rate(path):
    r = run(["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=sample_rate", "-of", "csv=p=0", path], capture=True)
    return int(r.stdout.strip())


def video_frame_count(path):
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=nb_frames", "-of", "csv=p=0", path], capture=True)
    return int(r.stdout.strip())


def audio_sample_count(path):
    """Length of a PCM file in samples, or None if ffprobe can't tell."""
    r = run(["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=duration_ts", "-of", "csv=p=0", path], capture=True)
    try:
        return int(r.stdout.strip())
    except ValueError:
        return None


def choose_audio_track(tracks, requested_index, lang=None, canonical_lang_fn=None):
    if requested_index is not None:
        if requested_index < 0 or requested_index >= len(tracks):
            sys.exit(f"--audio-track {requested_index} is out of range (input has {len(tracks)} audio track(s)).")
        return tracks[requested_index]

    if lang:
        canon = canonical_lang_fn or (lambda c: (c or "").lower())
        matches = [t for t in tracks if canon(t["lang"]) == canon(lang)]
        if len(matches) == 1:
            print(f"Auto-selected audio track matching --lang {lang} (lang={matches[0]['lang']}, "
                  f"codec={matches[0]['codec_name']}, channels={matches[0]['channels']}).")
            return matches[0]
        elif len(matches) > 1:
            chosen = min(matches, key=lambda t: t["abs_index"])
            print(f"Auto-selected audio track matching --lang {lang} (lang={chosen['lang']}, "
                  f"codec={chosen['codec_name']}, channels={chosen['channels']}) -- "
                  f"picked the first of {len(matches)} tied match(es).")
            return chosen
        elif tracks:
            print(f"[!] --lang {lang} matched no audio track (available: "
                  f"{', '.join(sorted(set(t['lang'] for t in tracks)))}). Falling back to normal selection.")

    if len(tracks) <= 1:
        return tracks[0] if tracks else None

    print(f"Input has {len(tracks)} audio tracks:")
    for i, t in enumerate(tracks):
        print(describe_audio_track(i, t))

    if sys.stdin.isatty():
        while True:
            choice = input(f"Pick an audio track to use [0-{len(tracks)-1}] (blank for track 0): ").strip()
            if choice == "":
                return tracks[0]
            if choice.isdigit() and 0 <= int(choice) < len(tracks):
                return tracks[int(choice)]
            print("Invalid choice.")
    else:
        sys.exit("Multiple audio tracks found and no terminal to prompt in. "
                  "Re-run with --audio-track N (see the list above), or --list-audio to just see the options.")
