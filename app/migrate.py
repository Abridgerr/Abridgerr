"""
migrate.py -- Seamless one-time adoption from legacy bundled Radarr/Sonarr
databases (/config/radarr/radarr.db, /config/sonarr/sonarr.db) and existing
abridged media files on disk, so upgrading to the native UI preserves all
exclusions, chosen speeds, language overrides, and already-abridged files.
"""
import json
import re
import sqlite3
from pathlib import Path

from abridge_core.subtitles import canonical_lang

_SPEED_TOKEN_RE = re.compile(r"\bABRIDGED[.-](LIGHT|MEDIUM|HEAVY)\b", re.IGNORECASE)
_LANG_TAG_RE = re.compile(r"^abridgerr-lang-([a-z]{2,3})$", re.IGNORECASE)
_RUNTIME_TAG_RE = re.compile(r"^runtime-(\d+)-(\d+)-(\d+)$")
_EP_CODE_RE = re.compile(r"S(\d{1,2})E(\d{1,3})", re.IGNORECASE)


def log(msg):
    print(f"[migrate] {msg}", flush=True)


def detect_speed_from_filename(name):
    m = _SPEED_TOKEN_RE.search(name or "")
    return m.group(1).lower() if m else None


def read_legacy_radarr_state(config_dir):
    """Reads exclusions, per-movie speeds, language overrides, runtime tags,
    and existing abridged file paths from /config/radarr/radarr.db (read-only)."""
    db_path = Path(config_dir) / "radarr" / "radarr.db"
    result = {"excluded_tmdb_ids": set(), "movies": {}}
    if not db_path.exists():
        return result
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
    except sqlite3.Error as e:
        log(f"Couldn't open legacy radarr.db ({e}); skipping DB read.")
        return result
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "ImportExclusions" in tables:
            for r in con.execute("SELECT TmdbId FROM ImportExclusions"):
                if r["TmdbId"]:
                    result["excluded_tmdb_ids"].add(int(r["TmdbId"]))
        profiles = {}
        if "QualityProfiles" in tables:
            for r in con.execute("SELECT Id, Name FROM QualityProfiles"):
                name = (r["Name"] or "").strip().lower()
                if name in ("light", "medium", "heavy"):
                    profiles[r["Id"]] = name
        tags = {}
        if "Tags" in tables:
            for r in con.execute("SELECT Id, Label FROM Tags"):
                tags[r["Id"]] = r["Label"] or ""
        files_by_id = {}
        if "MovieFiles" in tables:
            for r in con.execute("SELECT Id, RelativePath, Size FROM MovieFiles"):
                files_by_id[r["Id"]] = dict(r)
        if "Movies" in tables and "MovieMetadata" in tables:
            query = """
                SELECT m.Path, m.Monitored, m.QualityProfileId, m.Tags, m.MovieFileId, mm.TmdbId
                FROM Movies m
                JOIN MovieMetadata mm ON m.MovieMetadataId = mm.Id
            """
            for r in con.execute(query):
                tmdb_id = int(r["TmdbId"])
                speed = profiles.get(r["QualityProfileId"], "heavy")
                if not r["Monitored"] and not r["MovieFileId"]:
                    speed = "off"
                tag_ids = json.loads(r["Tags"] or "[]")
                lang_override = None
                runtimes = None
                for tid in tag_ids:
                    label = tags.get(tid, "")
                    lm = _LANG_TAG_RE.match(label)
                    if lm:
                        lang_override = canonical_lang(lm.group(1))
                    rm = _RUNTIME_TAG_RE.match(label)
                    if rm:
                        light_m, diff_med, diff_heavy = map(int, rm.groups())
                        med_m = max(1, light_m - diff_med)
                        heavy_m = max(1, med_m - diff_heavy)
                        runtimes = {"light": float(light_m), "medium": float(med_m), "heavy": float(heavy_m)}
                output_path = ""
                output_size = 0
                output_speed = ""
                mf = files_by_id.get(r["MovieFileId"])
                if mf and r["Path"]:
                    cand = Path(r["Path"]) / mf["RelativePath"]
                    if cand.is_file():
                        output_path = str(cand)
                        output_size = cand.stat().st_size
                        output_speed = detect_speed_from_filename(cand.name) or speed
                result["movies"][tmdb_id] = {
                    "speed": speed,
                    "lang_override": lang_override,
                    "runtimes": runtimes,
                    "output_path": output_path,
                    "output_size": output_size,
                    "output_speed": output_speed,
                }
        log(f"Read legacy radarr.db: {len(result['movies'])} movies, "
            f"{len(result['excluded_tmdb_ids'])} exclusions.")
    except Exception as e:
        log(f"Error reading legacy radarr.db: {e}")
    finally:
        con.close()
    return result


def read_legacy_sonarr_state(config_dir):
    """Reads series exclusions, speeds, language overrides, and existing
    abridged episode files from /config/sonarr/sonarr.db (read-only)."""
    db_path = Path(config_dir) / "sonarr" / "sonarr.db"
    result = {"excluded_tvdb_ids": set(), "series": {}, "episode_files": {}}
    if not db_path.exists():
        return result
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
    except sqlite3.Error as e:
        log(f"Couldn't open legacy sonarr.db ({e}); skipping DB read.")
        return result
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "ImportListExclusions" in tables:
            for r in con.execute("SELECT TvdbId FROM ImportListExclusions"):
                if r["TvdbId"]:
                    result["excluded_tvdb_ids"].add(int(r["TvdbId"]))
        profiles = {}
        if "QualityProfiles" in tables:
            for r in con.execute("SELECT Id, Name FROM QualityProfiles"):
                name = (r["Name"] or "").strip().lower()
                if name in ("light", "medium", "heavy"):
                    profiles[r["Id"]] = name
        tags = {}
        if "Tags" in tables:
            for r in con.execute("SELECT Id, Label FROM Tags"):
                tags[r["Id"]] = r["Label"] or ""
        series_by_id = {}
        if "Series" in tables:
            for r in con.execute("SELECT Id, TvdbId, Path, Monitored, QualityProfileId, Tags FROM Series"):
                tvdb_id = int(r["TvdbId"])
                speed = profiles.get(r["QualityProfileId"], "heavy")
                tag_ids = json.loads(r["Tags"] or "[]")
                lang_override = None
                for tid in tag_ids:
                    lm = _LANG_TAG_RE.match(tags.get(tid, ""))
                    if lm:
                        lang_override = canonical_lang(lm.group(1))
                info = {
                    "tvdb_id": tvdb_id,
                    "path": r["Path"] or "",
                    "speed": speed,
                    "auto_abridge": bool(r["Monitored"]),
                    "lang_override": lang_override,
                }
                series_by_id[r["Id"]] = info
                result["series"][tvdb_id] = info
        if "EpisodeFiles" in tables and "Episodes" in tables:
            ep_map = {}
            for r in con.execute(
                "SELECT EpisodeFileId, SeasonNumber, EpisodeNumber FROM Episodes WHERE EpisodeFileId > 0"
            ):
                ep_map.setdefault(r["EpisodeFileId"], []).append((r["SeasonNumber"], r["EpisodeNumber"]))
            for r in con.execute("SELECT Id, SeriesId, SeasonNumber, RelativePath, Size FROM EpisodeFiles"):
                s_info = series_by_id.get(r["SeriesId"])
                if not s_info or not s_info["path"]:
                    continue
                cand = Path(s_info["path"]) / r["RelativePath"]
                if not cand.is_file():
                    continue
                eps = sorted(ep_map.get(r["Id"], []))
                speed = detect_speed_from_filename(cand.name) or s_info["speed"]
                for snum, epnum in eps:
                    result["episode_files"][(s_info["tvdb_id"], snum, epnum)] = {
                        "output_path": str(cand),
                        "output_size": cand.stat().st_size,
                        "output_speed": speed,
                    }
        log(f"Read legacy sonarr.db: {len(result['series'])} series, "
            f"{len(result['episode_files'])} episode files, "
            f"{len(result['excluded_tvdb_ids'])} exclusions.")
    except Exception as e:
        log(f"Error reading legacy sonarr.db: {e}")
    finally:
        con.close()
    return result


def scan_existing_movie_file(root_folder, source_folder):
    """Fallback disk check: finds an existing abridged .mkv/.mp4 in root_folder/source_folder."""
    if not root_folder or not source_folder:
        return None
    folder = Path(root_folder) / source_folder
    if not folder.is_dir():
        return None
    vids = [
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in (".mkv", ".mp4") and not p.name.startswith(".")
    ]
    if len(vids) == 1:
        p = vids[0]
        return {
            "output_path": str(p),
            "output_size": p.stat().st_size,
            "output_speed": detect_speed_from_filename(p.name) or "heavy",
        }
    return None


def scan_existing_episode_file(root_folder, source_folder, season_number, episode_numbers):
    """Fallback disk check: finds an existing abridged .mkv/.mp4 matching SxxExx under the show folder."""
    if not root_folder or not source_folder or not episode_numbers:
        return None
    show_dir = Path(root_folder) / source_folder
    if not show_dir.is_dir():
        return None
    ep_target = (int(season_number), int(episode_numbers[0]))
    for ext in ("*.mkv", "*.mp4"):
        for p in show_dir.rglob(ext):
            if p.name.startswith("."):
                continue
            m = _EP_CODE_RE.search(p.name)
            if m and (int(m.group(1)), int(m.group(2))) == ep_target:
                return {
                    "output_path": str(p),
                    "output_size": p.stat().st_size,
                    "output_speed": detect_speed_from_filename(p.name) or "heavy",
                }
    return None
