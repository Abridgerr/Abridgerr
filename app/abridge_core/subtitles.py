"""Subtitle parsing, SDH filtering, language normalization, PGS OCR, and track selection."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .probe import (
    count_subtitle_events,
    describe_track,
    is_forced_track,
    is_hi_track_title,
    subtitle_line_count,
    subtitle_priority_tier,
)
from .runner import run

SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[.,](\d{3})"
)
_BRACKET_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_TAG_RE = re.compile(r"<[^>]*>|\{\\[^}]*\}")
_MUSIC_RE = re.compile(r"[\u266A\u266B\u266C\u2669]")

# ISO 639-2 bibliographic -> terminological mapping.
_ISO639_2_B_TO_T = {
    "alb": "sqi", "arm": "hye", "baq": "eus", "bur": "mya", "chi": "zho", "cze": "ces", "dut": "nld",
    "fre": "fra", "geo": "kat", "ger": "deu", "gre": "ell", "ice": "isl", "mac": "mkd", "mao": "mri",
    "may": "msa", "per": "fas", "rum": "ron", "slo": "slk", "tib": "bod", "wel": "cym",
}

_ISO639_1_TO_2T = {
    "ar": "ara", "bg": "bul", "ca": "cat", "cs": "ces", "da": "dan", "de": "deu", "el": "ell",
    "en": "eng", "es": "spa", "et": "est", "fa": "fas", "fi": "fin", "fr": "fra", "he": "heb",
    "hi": "hin", "hr": "hrv", "hu": "hun", "id": "ind", "is": "isl", "it": "ita", "ja": "jpn",
    "ko": "kor", "lt": "lit", "lv": "lav", "ms": "msa", "nb": "nob", "nl": "nld", "no": "nor",
    "pl": "pol", "pt": "por", "ro": "ron", "ru": "rus", "sk": "slk", "sl": "slv", "sr": "srp",
    "sv": "swe", "sw": "swa", "th": "tha", "tl": "tgl", "tr": "tur", "uk": "ukr", "vi": "vie",
    "zh": "zho",
}

# Matches the tesseract-ocr-<lang> packs installed in the Docker image.
CROSS_LANG_OCR_LANGS = {"eng", "spa", "fra", "deu", "ita", "por"}
PARTIAL_TRACK_RATIO = 0.5

# Misread music-note recovery patterns for pgsrip/Tesseract output.
_OCR_NOTES_ONLY_RE = re.compile(r"^[a-z\[\]~]{1,2}(?:\s+[a-z\[\]~]{1,2})?$")
_OCR_NOTE_START_RE = re.compile(r"^(-\s?)?[fjJ~\[]\s+")
_OCR_NOTE_END_RE = re.compile(r"\s+[fjJ\[]$")
_OCR_NOTE_MAX_CONFIDENCE = 0.7


def _ts_to_sec(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def sec_to_srt_ts(t):
    total_ms = max(0, int(round(t * 1000)))
    h, rem = divmod(total_ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_subtitles(path):
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        content = f.read()

    blocks = []
    lines = content.splitlines()
    cur_text = []
    cur_times = None
    for idx, line in enumerate(lines):
        m = SRT_TIME_RE.search(line)
        if m:
            if cur_times is not None:
                blocks.append((cur_times[0], cur_times[1], cur_text))
            start = _ts_to_sec(*m.groups()[0:4])
            end = _ts_to_sec(*m.groups()[4:8])
            cur_times = (start, end)
            cur_text = []
        elif line.strip() == "":
            if cur_times is not None:
                blocks.append((cur_times[0], cur_times[1], cur_text))
                cur_times = None
                cur_text = []
        else:
            if cur_times is not None:
                stripped = line.strip()
                if stripped.upper() == "WEBVTT":
                    continue
                if stripped.isdigit() and idx + 1 < len(lines) and SRT_TIME_RE.search(lines[idx + 1]):
                    continue
                cur_text.append(line)
    if cur_times is not None:
        blocks.append((cur_times[0], cur_times[1], cur_text))
    blocks.sort(key=lambda b: b[0])
    return blocks


def is_sdh_line(line):
    plain = _TAG_RE.sub("", line).strip()
    if not plain:
        return True
    if _MUSIC_RE.search(plain):
        return True
    without_brackets = _BRACKET_RE.sub("", plain).strip()
    return without_brackets == ""


def filter_sdh(sub_entries):
    kept = []
    dropped = 0
    for (s, e, text_lines) in sub_entries:
        joined_plain = _TAG_RE.sub("", " ".join(text_lines)).strip()
        if not joined_plain or _BRACKET_RE.sub("", joined_plain).strip() == "":
            dropped += 1
            continue
        meaningful = [l for l in text_lines if not is_sdh_line(l)]
        if meaningful:
            kept.append((s, e, meaningful))
        else:
            dropped += 1
    return kept, dropped


def write_srt(path, entries):
    with open(path, "w", encoding="utf-8") as f:
        for i, (start, end, text_lines) in enumerate(entries, 1):
            f.write(f"{i}\n")
            f.write(f"{sec_to_srt_ts(start)} --> {sec_to_srt_ts(end)}\n")
            f.write("\n".join(text_lines) + "\n\n")


def build_segment_srt(sub_entries, seg_start, seg_end, out_path, speed_factor=1.0):
    entries = []
    for (s, e, text_lines) in sub_entries:
        if e <= seg_start or s >= seg_end:
            continue
        new_s = max(0.0, s - seg_start) / speed_factor
        new_e = (min(seg_end, e) - seg_start) / speed_factor
        if new_e <= new_s + 0.01:
            continue
        entries.append((new_s, new_e, text_lines))
    if not entries:
        return False
    write_srt(out_path, entries)
    return True


def ffmpeg_escape_filter_path(path):
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def canonical_lang(code):
    """Normalizes 2-letter ISO 639-1 and 3-letter ISO 639-2 B/T codes to lowercase ISO 639-2/T."""
    code = (code or "").strip().lower()
    if len(code) == 2:
        if code in _ISO639_1_TO_2T:
            return _ISO639_1_TO_2T[code]
        try:
            from babelfish import Language
            return Language.fromalpha2(code).alpha3
        except Exception:
            return code
    return _ISO639_2_B_TO_T.get(code, code)


def lang_alpha3_to_alpha2(lang_code):
    """Converts an ISO 639-1 or ISO 639-2 language code to a 2-letter code for pgsrip."""
    canon = canonical_lang(lang_code)
    try:
        from babelfish import Language
        return Language(canon).alpha2
    except Exception:
        for a2, a3 in _ISO639_1_TO_2T.items():
            if a3 == canon:
                return a2
        return None


def extract_embedded_subtitle(path, abs_stream_index, out_srt_path):
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-i", path,
        "-map", f"0:{abs_stream_index}", "-c:s", "srt",
        out_srt_path,
    ]
    r = run(cmd)
    if r.returncode != 0:
        raise RuntimeError(f"Failed to extract subtitle track {abs_stream_index}:\n{r.stderr[-2000:]}")


def darken_transparent_palette_entries(sup_path):
    """Rewrites fully transparent bright palette entries in a PGS .sup file to dark
    so pgsrip (which checks luminance alone) treats them as background."""
    with open(sup_path, "rb") as f:
        data = bytearray(f.read())
    changed = 0
    pos = 0
    while pos + 13 <= len(data) and data[pos:pos + 2] == b"PG":
        seg_type = data[pos + 10]
        size = int.from_bytes(data[pos + 11:pos + 13], "big")
        body = pos + 13
        if seg_type == 0x14:
            end = min(body + size, len(data))
            for k in range(body + 2, end - 4, 5):
                if data[k + 4] == 0 and data[k + 1] >= 128:
                    data[k + 1:k + 4] = b"\x10\x80\x80"
                    changed += 1
        pos = body + size
    if changed:
        with open(sup_path, "wb") as f:
            f.write(data)
        print(f"  Darkened {changed} transparent-but-bright palette entr(y/ies) so OCR reads them as background.")


def fix_ocr_music_notes(srt_path, pgsrip_tmp):
    """Restores misread music notes in pgsrip's SRT using cue confidences from ocr.json."""
    found = list(Path(pgsrip_tmp).glob("pgsrip-*/*/ocr.json"))
    try:
        cues = json.loads(found[0].read_text())["cues"] if len(found) == 1 else None
    except (OSError, ValueError, KeyError):
        cues = None
    if cues is None:
        print("  [!] Couldn't read pgsrip's OCR confidences; music notes left as OCR'd.")
        return
    confidence = {}
    for c in cues:
        m = re.match(r"(\d+):(\d+):(\d+),(\d+)$", c.get("start") or "")
        if m:
            confidence[round(_ts_to_sec(*m.groups()), 3)] = c.get("confidence", 1.0)

    entries = parse_subtitles(srt_path)
    fixed = []
    notes = dropped = 0
    for start, end, lines in entries:
        low = confidence.get(round(start, 3), 1.0) <= _OCR_NOTE_MAX_CONFIDENCE
        changed = False
        if low and _OCR_NOTES_ONLY_RE.match(" ".join(l.strip() for l in lines)):
            new, changed = ["♪"], True
        else:
            new = []
            for line in lines:
                text = line.strip()
                if low:
                    text = _OCR_NOTE_END_RE.sub(" ♪", _OCR_NOTE_START_RE.sub(r"\1♪ ", text))
                if not re.search(r"[^\W_]|[♪♫♬♩]", text):
                    changed = True
                    continue
                if text != line.strip():
                    changed = True
                    new.append(text)
                else:
                    new.append(line)
        if changed:
            if new:
                notes += 1
            else:
                dropped += 1
        if new:
            fixed.append((start, end, new))
    if notes or dropped:
        write_srt(srt_path, fixed)
        print(f"  Fixed {notes} OCR'd cue(s) (misread music notes, stray punctuation), "
              f"dropped {dropped} left empty.")


def _ocr_cache_path(input_path, abs_stream_index, alpha2):
    cache_dir = (os.environ.get("ABRIDGERR_OCR_CACHE_DIR") or "").strip()
    if not cache_dir:
        return None
    try:
        real = os.path.realpath(input_path)
        st = os.stat(real)
    except OSError:
        return None
    key_raw = f"{real}|{st.st_size}|{int(st.st_mtime)}|{abs_stream_index}|{alpha2}"
    digest = hashlib.sha256(key_raw.encode("utf-8", errors="replace")).hexdigest()[:24]
    return os.path.join(cache_dir, f"{digest}_s{abs_stream_index}_{alpha2}.srt")


def ocr_pgs_subtitle(input_path, abs_stream_index, lang_alpha3, tmpdir, events=None):
    """OCRs an embedded bitmap (PGS) subtitle track into an SRT via pgsrip + Tesseract.
    Caches the untouched OCR result in ABRIDGERR_OCR_CACHE_DIR (keyed by source file
    path/size/mtime + stream index + language) so subsequent encodes, speed switches,
    and re-abridges reuse it instantly without re-scanning or re-OCRing."""
    alpha2 = lang_alpha3_to_alpha2(lang_alpha3)
    if not alpha2:
        print(f"[!] Can't OCR: unrecognized language code {lang_alpha3!r} for this subtitle track.")
        return None

    srt_path = os.path.join(tmpdir, f"ocr_subs.{abs_stream_index}.{alpha2}.srt")
    cache_path = _ocr_cache_path(input_path, abs_stream_index, alpha2)
    if cache_path and os.path.isfile(cache_path):
        try:
            if os.path.getsize(cache_path) > 0:
                shutil.copy2(cache_path, srt_path)
                print(f"Using cached OCR subtitle (stream #{abs_stream_index}, lang={lang_alpha3}) -- skipped pgsrip/Tesseract.")
                return srt_path
        except OSError:
            pass

    check = subprocess.run([sys.executable, "-m", "pgsrip", "--help"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if check.returncode != 0:
        print(f"[!] pgsrip not usable via '{sys.executable} -m pgsrip' -- can't OCR the bitmap subtitle "
              f"track. Actual error:\n{(check.stderr or '(no stderr)').strip()[-1000:]}")
        return None

    sup_path = os.path.join(tmpdir, f"ocr_subs.{abs_stream_index}.{alpha2}.sup")
    print(f"Extracting bitmap subtitle track (stream #{abs_stream_index}) for OCR...")
    if events is not None:
        events.emit("phase", phase="extracting_subs")
    cmd = ["ffmpeg", "-nostdin", "-y", "-i", input_path,
           "-map", f"0:{abs_stream_index}", "-c:s", "copy", sup_path]
    r = run(cmd)
    if r.returncode != 0 or not os.path.exists(sup_path):
        print(f"[!] Failed to extract the bitmap subtitle track for OCR:\n{(r.stderr or '')[-1000:]}")
        return None
    darken_transparent_palette_entries(sup_path)

    print(f"OCRing bitmap subtitle track (stream #{abs_stream_index}, lang={lang_alpha3}) via pgsrip/Tesseract...")
    if events is not None:
        events.emit("phase", phase="ocring_subs")
    pgsrip_tmp = os.path.join(tmpdir, f"pgsrip_{abs_stream_index}")
    os.makedirs(pgsrip_tmp, exist_ok=True)
    r = run([sys.executable, "-m", "pgsrip", sup_path, "-l", alpha2, "-f", "--keep-temp-files"],
            capture=True, env=dict(os.environ, TMPDIR=pgsrip_tmp))
    if not os.path.exists(srt_path):
        print(f"[!] pgsrip did not produce an SRT file -- OCR failed. Output:\n{(r.stdout or '')[-1500:]}\n"
              f"      Check that tesseract-ocr-{alpha2} (or the matching language pack) is installed.")
        return None
    fix_ocr_music_notes(srt_path, pgsrip_tmp)
    if cache_path:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            tmp_cache = f"{cache_path}.{os.getpid()}.tmp"
            shutil.copy2(srt_path, tmp_cache)
            os.replace(tmp_cache, cache_path)
        except OSError:
            pass
    print(f"OCR complete: {srt_path}")
    return srt_path


def best_non_forced_track(tracks):
    candidates = [t for t in tracks if not is_forced_track(t)]
    if not candidates:
        return None
    return min(candidates, key=lambda t: (subtitle_priority_tier(t), t["abs_index"]))


def extract_and_filter_subtitle(input_path, track, tmpdir, events=None):
    if track.get("needs_ocr"):
        extracted_path = ocr_pgs_subtitle(input_path, track["abs_index"], track["lang"], tmpdir, events=events)
    else:
        extracted_path = os.path.join(tmpdir, f"extract_{track['abs_index']}.srt")
        extract_embedded_subtitle(input_path, track["abs_index"], extracted_path)
    if not extracted_path or not os.path.exists(extracted_path):
        return None
    entries = parse_subtitles(extracted_path)
    filtered, _ = filter_sdh(entries)
    return filtered if filtered else None


def cross_lang_candidate_tracks(tracks, target_lang):
    langs, seen = [], set()
    for t in tracks:
        lang = canonical_lang(t["lang"])
        if lang in CROSS_LANG_OCR_LANGS and lang != canonical_lang(target_lang) and lang not in seen:
            seen.add(lang)
            langs.append(lang)
    out = []
    for lang in langs:
        best = best_non_forced_track([t for t in tracks if canonical_lang(t["lang"]) == lang])
        if best is not None:
            out.append(best)
    return out


def gather_cross_lang_dialog_ranges(input_path, tracks, target_lang, tmpdir, events=None):
    """Picks one other-language track to recover on-screen text (signage, title
    cards) that the target language's track doesn't translate."""
    for best in cross_lang_candidate_tracks(tracks, target_lang):
        lang = best["lang"]
        track = dict(best)
        track["needs_ocr"] = not track["is_text"]
        try:
            filtered = extract_and_filter_subtitle(input_path, track, tmpdir, events=events)
        except Exception as e:
            print(f"  [!] Couldn't extract {lang} track for cross-language dialog detection, "
                  f"trying next candidate: {e}")
            continue
        if filtered:
            return [(s, e) for s, e, _ in filtered]
    return []


def _without_partial_tracks(lang_matches, tracks, lang, input_path=None, events=None):
    non_forced = [t for t in lang_matches if not is_forced_track(t)]
    if len(non_forced) <= 1:
        return lang_matches
    alt_candidates = cross_lang_candidate_tracks(tracks, lang)
    if not alt_candidates:
        return lang_matches
    if input_path and any(t["events"] is None for t in non_forced + alt_candidates):
        count_subtitle_events(input_path, tracks, events=events)
    non_hi_counts = [subtitle_line_count(t) for t in alt_candidates
                     if not is_hi_track_title(t["title"]) and subtitle_line_count(t) is not None]
    all_counts = [subtitle_line_count(t) for t in alt_candidates if subtitle_line_count(t) is not None]
    ref_pool = sorted(non_hi_counts or all_counts)
    if not ref_pool:
        return lang_matches
    mid = len(ref_pool) // 2
    ref_lines = ref_pool[mid] if len(ref_pool) % 2 else (ref_pool[mid - 1] + ref_pool[mid]) / 2.0
    kept, dropped = [], []
    for t in lang_matches:
        lines = subtitle_line_count(t)
        (dropped if lines is not None and lines < ref_lines * PARTIAL_TRACK_RATIO else kept).append(t)
    if not kept:
        return lang_matches
    for t in dropped:
        title_bit = f' "{t["title"]}"' if t["title"] else ""
        print(f"Skipping partial subtitle track #{t['abs_index']}{title_bit}: ~{subtitle_line_count(t):.0f} "
              f"line(s) vs ~{ref_lines:.0f} reference median (under "
              f"{PARTIAL_TRACK_RATIO:.0%}), so it only covers part of the film.")
    return kept


def _offer_ocr(bitmap_track):
    if not sys.stdin.isatty():
        print(f"Track is bitmap/image-based (codec={bitmap_track['codec_name']}) and no terminal to prompt "
              f"in for OCR consent -- skipping. Re-run with --lang or --sub-track to OCR it automatically.")
        return None
    choice = input(f"This track is bitmap/image-based (codec={bitmap_track['codec_name']}) and can't be "
                   f"auto-extracted as text directly. OCR it with pgsrip/Tesseract instead? [y/N]: ").strip().lower()
    if choice != "y":
        return None
    chosen = dict(bitmap_track)
    chosen["needs_ocr"] = True
    return chosen


def choose_subtitle_track(tracks, requested_index, lang=None, input_path=None, events=None):
    text_tracks = [t for t in tracks if t["is_text"]]
    bitmap_tracks = [t for t in tracks if not t["is_text"]]

    if requested_index is not None:
        if requested_index < 0 or requested_index >= len(tracks):
            sys.exit(f"--sub-track {requested_index} is out of range (input has {len(tracks)} subtitle track(s)).")
        chosen = dict(tracks[requested_index])
        if not chosen["is_text"]:
            print(f"Track [{requested_index}] is bitmap/image-based (codec={chosen['codec_name']}) -- "
                  f"will OCR it (explicitly requested via --sub-track).")
            chosen["needs_ocr"] = True
        return chosen

    if lang:
        lang_matches = [t for t in tracks if canonical_lang(t["lang"]) == canonical_lang(lang)]
        lang_matches = _without_partial_tracks(lang_matches, tracks, lang, input_path=input_path, events=events)
        best = best_non_forced_track(lang_matches)
        if best is not None:
            non_forced_count = sum(1 for t in lang_matches if not is_forced_track(t))
            kind = "text" if best["is_text"] else "PGS/bitmap"
            hi_tag = " HI/SDH" if is_hi_track_title(best["title"]) else ""
            title_bit = f', title="{best["title"]}"' if best["title"] else ""
            print(f"Auto-selected {kind}{hi_tag} subtitle track matching --lang {lang} "
                  f"(lang={best['lang']}, codec={best['codec_name']}{title_bit}) -- "
                  f"{non_forced_count} track(s) matched, chose by PGS-non-HI > PGS-HI > "
                  f"text-non-HI > text-HI priority.")
            chosen = dict(best)
            if not chosen["is_text"]:
                chosen["needs_ocr"] = True
            return chosen
        elif lang_matches:
            print(f"[!] --lang {lang} only matched {len(lang_matches)} FORCED subtitle track(s) -- "
                  f"these only cover foreign-language snippets, not full dialogue, so none were "
                  f"auto-selected. Pick one explicitly via --sub-track if that's really what you want.")
        elif tracks:
            print(f"[!] --lang {lang} matched no subtitle track of any kind (available: "
                  f"{', '.join(sorted(set(t['lang'] for t in tracks)))}). Falling back to normal selection.")

    if len(tracks) == 1:
        t = tracks[0]
        if t["is_text"]:
            return t
        print(f"Input has one subtitle track and it's bitmap/image-based (codec={t['codec_name']}).")
        return _offer_ocr(t)

    print(f"Input has {len(tracks)} subtitle tracks:")
    for i, t in enumerate(tracks):
        print(describe_track(i, t))

    if not text_tracks and not bitmap_tracks:
        print("No subtitle tracks usable.")
        return None

    if sys.stdin.isatty():
        while True:
            choice = input(f"Pick a track to use [0-{len(tracks)-1}] (blank to skip): ").strip()
            if choice == "":
                return None
            if choice.isdigit() and 0 <= int(choice) < len(tracks):
                t = tracks[int(choice)]
                if t["is_text"]:
                    return t
                return _offer_ocr(t)
            print("Invalid choice.")
    else:
        sys.exit("Multiple subtitle tracks found and no terminal to prompt in. "
                  "Re-run with --sub-track N (see the list above) -- add it to a bitmap track to OCR it "
                  "automatically -- or --lang, or --list-subs to just see the options.")
