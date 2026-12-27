"""
db.py -- Thread-safe SQLite state store for abridgerr's native library,
episode tracking, job queue/history, probe cache, and runtime settings.
"""
import json
import sqlite3
import threading
import time
from pathlib import Path

VALID_SPEEDS = ("off", "original", "light", "medium", "heavy")
ENCODE_SPEEDS = ("light", "medium", "heavy")
OUTPUT_SPEEDS = ("original", "light", "medium", "heavy")

DEFAULT_SETTINGS = {
    "default_movie_speed": "heavy",
    "default_show_speed": "heavy",
    "auto_abridge_movies": True,
    "auto_abridge_shows": True,
    "delete_on_source_removed": False,
    "embed_subs": True,
    "burn_subs": False,
    "cross_lang_detection": True,
    "encoder": "auto",
    "video_codec": "hevc",
    "video_quality": 20,
    "min_free_gb": 20.0,
    "jobs_parallelism": 4,
    "sync_interval_minutes": 5,
    "movielens_min_ratings": 5,
    "movielens_refresh_days": 30,
    "speed_rules": [],
    "plex_url": "",
    "plex_token": "",
    "jellyfin_url": "",
    "jellyfin_api_key": "",
}

_SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS movies (
    tmdb_id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL,
    imdb_id TEXT DEFAULT '',
    title TEXT NOT NULL,
    sort_title TEXT NOT NULL,
    year INTEGER DEFAULT 0,
    overview TEXT DEFAULT '',
    runtime_min REAL DEFAULT 0,
    genres_json TEXT DEFAULT '[]',
    rating REAL DEFAULT 0,
    imdb_rating REAL,
    imdb_votes INTEGER DEFAULT 0,
    rt_critics INTEGER,
    rt_audience INTEGER,
    rt_certified INTEGER DEFAULT 0,
    rt_url TEXT DEFAULT '',
    rt_checked_at REAL DEFAULT 0,
    studio TEXT DEFAULT '',
    studio_card_ts REAL,
    certification TEXT DEFAULT '',
    original_language TEXT DEFAULT '',
    digital_release TEXT DEFAULT '',
    ml_movie_id INTEGER,
    ml_prediction REAL,
    ml_user_rating REAL,
    ml_num_ratings INTEGER DEFAULT 0,
    ml_checked_at REAL DEFAULT 0,
    poster_url TEXT DEFAULT '',
    fanart_url TEXT DEFAULT '',
    source_file_id INTEGER,
    source_path TEXT DEFAULT '',
    source_rel_path TEXT DEFAULT '',
    source_folder TEXT DEFAULT '',
    source_size INTEGER DEFAULT 0,
    source_quality TEXT DEFAULT '',
    source_scene_name TEXT DEFAULT '',
    source_release_group TEXT DEFAULT '',
    source_date_added TEXT DEFAULT '',
    source_present INTEGER DEFAULT 1,
    speed TEXT NOT NULL DEFAULT 'heavy',
    speed_manual INTEGER NOT NULL DEFAULT 0,
    lang_override TEXT,
    audio_track INTEGER,
    sub_track INTEGER,
    embed_subs INTEGER,
    burn_subs INTEGER,
    extra_args TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'idle',
    output_path TEXT DEFAULT '',
    output_size INTEGER DEFAULT 0,
    output_speed TEXT DEFAULT '',
    abridged_source_file_id INTEGER,
    abridged_runtime_min REAL,
    dialog_pct REAL,
    runtimes_json TEXT,
    timeline_json TEXT,
    last_error TEXT DEFAULT '',
    updated_at REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS series (
    tvdb_id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL,
    imdb_id TEXT DEFAULT '',
    title TEXT NOT NULL,
    sort_title TEXT NOT NULL,
    year INTEGER DEFAULT 0,
    overview TEXT DEFAULT '',
    runtime_min REAL DEFAULT 0,
    genres_json TEXT DEFAULT '[]',
    network TEXT DEFAULT '',
    rating REAL DEFAULT 0,
    imdb_rating REAL,
    imdb_votes INTEGER DEFAULT 0,
    rt_critics INTEGER,
    rt_audience INTEGER,
    rt_certified INTEGER DEFAULT 0,
    rt_url TEXT DEFAULT '',
    rt_checked_at REAL DEFAULT 0,
    original_language TEXT DEFAULT '',
    poster_url TEXT DEFAULT '',
    fanart_url TEXT DEFAULT '',
    source_path TEXT DEFAULT '',
    source_folder TEXT DEFAULT '',
    source_present INTEGER DEFAULT 1,
    speed TEXT NOT NULL DEFAULT 'heavy',
    auto_abridge INTEGER NOT NULL DEFAULT 1,
    lang_override TEXT,
    updated_at REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS seasons (
    tvdb_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL,
    speed_override TEXT,
    PRIMARY KEY (tvdb_id, season_number)
);

CREATE TABLE IF NOT EXISTS episode_files (
    source_file_id INTEGER PRIMARY KEY,
    tvdb_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL,
    episode_numbers_json TEXT NOT NULL DEFAULT '[]',
    episode_title TEXT DEFAULT '',
    episode_overview TEXT DEFAULT '',
    air_date TEXT DEFAULT '',
    runtime_min REAL DEFAULT 0,
    source_path TEXT NOT NULL,
    source_rel_path TEXT NOT NULL,
    source_size INTEGER DEFAULT 0,
    source_quality TEXT DEFAULT '',
    source_scene_name TEXT DEFAULT '',
    source_release_group TEXT DEFAULT '',
    source_date_added TEXT DEFAULT '',
    source_present INTEGER DEFAULT 1,
    speed_override TEXT,
    lang_override TEXT,
    audio_track INTEGER,
    sub_track INTEGER,
    status TEXT NOT NULL DEFAULT 'idle',
    output_path TEXT DEFAULT '',
    output_size INTEGER DEFAULT 0,
    output_speed TEXT DEFAULT '',
    abridged_source_file_id INTEGER,
    abridged_runtime_min REAL,
    dialog_pct REAL,
    runtimes_json TEXT,
    timeline_json TEXT,
    last_error TEXT DEFAULT '',
    updated_at REAL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_ep_tvdb ON episode_files (tvdb_id, season_number);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL DEFAULT 'encode',
    media_type TEXT NOT NULL,
    media_key TEXT NOT NULL,
    title TEXT NOT NULL,
    subtitle TEXT DEFAULT '',
    poster_url TEXT DEFAULT '',
    source_path TEXT NOT NULL,
    target_path TEXT NOT NULL,
    speed TEXT NOT NULL,
    lang TEXT NOT NULL,
    audio_track INTEGER,
    sub_track INTEGER,
    embed_subs INTEGER DEFAULT 1,
    burn_subs INTEGER DEFAULT 0,
    cross_lang INTEGER DEFAULT 1,
    purge_cache INTEGER NOT NULL DEFAULT 0,
    extra_args_json TEXT DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'queued',
    phase TEXT DEFAULT 'queued',
    percentage REAL DEFAULT 0.0,
    segments_done INTEGER DEFAULT 0,
    segments_total INTEGER DEFAULT 0,
    eta_seconds REAL,
    encoder_used TEXT DEFAULT '',
    source_size INTEGER DEFAULT 0,
    output_size INTEGER DEFAULT 0,
    summary TEXT DEFAULT '',
    runtimes_json TEXT,
    error TEXT DEFAULT '',
    log_tail TEXT DEFAULT '',
    priority INTEGER DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status, priority DESC, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_jobs_media ON jobs (media_type, media_key);

CREATE TABLE IF NOT EXISTS probe_cache (
    path TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    result_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _loads(raw, default=None):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _movie_dict(row):
    d = dict(row)
    d["genres"] = _loads(d.pop("genres_json", "[]"), [])
    d["runtimes"] = _loads(d.pop("runtimes_json", None), None)
    d["timeline"] = _loads(d.pop("timeline_json", None), [])
    d["source_present"] = bool(d.get("source_present"))
    d["speed_manual"] = bool(d.get("speed_manual"))
    d["rt_certified"] = bool(d.get("rt_certified"))
    if d.get("embed_subs") is not None:
        d["embed_subs"] = bool(d["embed_subs"])
    if d.get("burn_subs") is not None:
        d["burn_subs"] = bool(d["burn_subs"])
    # Compute savings minutes when completed
    rt = d.get("runtime_min") or 0
    abt = d.get("abridged_runtime_min")
    if abt is None and d.get("runtimes") and d.get("output_speed") in d["runtimes"]:
        abt = d["runtimes"][d["output_speed"]]
    d["saved_min"] = round(max(0.0, rt - abt), 1) if (rt and abt) else None
    d["needs_upgrade"] = bool(
        d["speed"] in OUTPUT_SPEEDS
        and d["status"] == "completed"
        and (
            (d.get("source_file_id") and d.get("abridged_source_file_id") != d.get("source_file_id"))
            or (d.get("output_speed") and d["output_speed"] != d["speed"])
        )
    )
    return d


def _episode_dict(row, series_speed="heavy", season_speed=None):
    d = dict(row)
    d["episode_numbers"] = _loads(d.pop("episode_numbers_json", "[]"), [])
    d["runtimes"] = _loads(d.pop("runtimes_json", None), None)
    d["timeline"] = _loads(d.pop("timeline_json", None), [])
    d["source_present"] = bool(d.get("source_present"))
    d["speed_manual"] = bool(d.get("speed_manual"))
    d["rt_certified"] = bool(d.get("rt_certified"))
    effective = d.get("speed_override") or season_speed or series_speed or "off"
    d["effective_speed"] = effective
    rt = d.get("runtime_min") or 0
    abt = d.get("abridged_runtime_min")
    if abt is None and d.get("runtimes") and d.get("output_speed") in d["runtimes"]:
        abt = d["runtimes"][d["output_speed"]]
    d["saved_min"] = round(max(0.0, rt - abt), 1) if (rt and abt) else None
    return d


def _job_dict(row):
    d = dict(row)
    d["job_type"] = d.get("job_type") or "encode"
    d["extra_args"] = _loads(d.pop("extra_args_json", "[]"), [])
    d["runtimes"] = _loads(d.pop("runtimes_json", None), None)
    d["embed_subs"] = bool(d.get("embed_subs"))
    d["burn_subs"] = bool(d.get("burn_subs"))
    d["cross_lang"] = bool(d.get("cross_lang"))
    d["purge_cache"] = bool(d.get("purge_cache"))
    return d


class Database:
    def __init__(self, path, env_defaults=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            # Lightweight schema migrations for existing DBs
            movie_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(movies)")}
            for col_name, col_def in (
                ("digital_release", "TEXT DEFAULT ''"),
                ("imdb_rating", "REAL"),
                ("imdb_votes", "INTEGER DEFAULT 0"),
                ("rt_critics", "INTEGER"),
                ("rt_audience", "INTEGER"),
                ("rt_certified", "INTEGER DEFAULT 0"),
                ("rt_url", "TEXT DEFAULT ''"),
                ("rt_checked_at", "REAL DEFAULT 0"),
                ("ml_movie_id", "INTEGER"),
                ("ml_prediction", "REAL"),
                ("ml_user_rating", "REAL"),
                ("ml_num_ratings", "INTEGER DEFAULT 0"),
                ("ml_checked_at", "REAL DEFAULT 0"),
                ("speed_manual", "INTEGER NOT NULL DEFAULT 0"),
                ("studio_card_ts", "REAL"),
            ):
                if col_name not in movie_cols:
                    self._conn.execute(f"ALTER TABLE movies ADD COLUMN {col_name} {col_def}")
                    if col_name == "speed_manual":
                        # Treat pre-existing completed/skipped movies as manual so rules don't unexpectedly re-encode them.
                        self._conn.execute(
                            "UPDATE movies SET speed_manual=1 WHERE status IN ('completed', 'skipped') OR output_path != ''"
                        )
            series_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(series)")}
            for col_name, col_def in (
                ("imdb_rating", "REAL"),
                ("imdb_votes", "INTEGER DEFAULT 0"),
                ("rt_critics", "INTEGER"),
                ("rt_audience", "INTEGER"),
                ("rt_certified", "INTEGER DEFAULT 0"),
                ("rt_url", "TEXT DEFAULT ''"),
                ("rt_checked_at", "REAL DEFAULT 0"),
            ):
                if col_name not in series_cols:
                    self._conn.execute(f"ALTER TABLE series ADD COLUMN {col_name} {col_def}")
            job_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(jobs)")}
            if "job_type" not in job_cols:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN job_type TEXT NOT NULL DEFAULT 'encode'")
            if "purge_cache" not in job_cols:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN purge_cache INTEGER NOT NULL DEFAULT 0")
            # Re-queue any jobs left in "encoding" state from a prior restart
            self._conn.execute(
                "UPDATE jobs SET status='queued', phase='queued', percentage=0, "
                "segments_done=0, eta_seconds=NULL, started_at=NULL WHERE status='encoding'"
            )
            self._conn.execute("UPDATE movies SET status='queued' WHERE status='encoding'")
            self._conn.execute("UPDATE episode_files SET status='queued' WHERE status='encoding'")
            self._conn.commit()
        self._init_settings(env_defaults or {})

    def close(self):
        with self._lock:
            self._conn.close()

    def _init_settings(self, env_defaults):
        merged = {**DEFAULT_SETTINGS, **{k: v for k, v in env_defaults.items() if v is not None}}
        with self._lock:
            existing = {
                r["key"]: _loads(r["value"], r["value"])
                for r in self._conn.execute("SELECT key, value FROM settings")
            }
            for k, v in merged.items():
                if k not in existing:
                    self._conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?)",
                        (k, json.dumps(v)),
                    )
                elif k in env_defaults and env_defaults[k] and existing.get(k) == "":
                    self._conn.execute(
                        "UPDATE settings SET value=? WHERE key=?",
                        (json.dumps(env_defaults[k]), k),
                    )
            self._conn.commit()

    # --- meta & settings ---------------------------------------------------

    def get_meta(self, key, default=None):
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def get_settings(self):
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            out = dict(DEFAULT_SETTINGS)
            for r in rows:
                out[r["key"]] = _loads(r["value"], r["value"])
            return out

    def update_settings(self, patch):
        allowed = set(DEFAULT_SETTINGS.keys())
        with self._lock:
            for k, v in patch.items():
                if k in allowed:
                    self._conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (k, json.dumps(v)),
                    )
            self._conn.commit()
        return self.get_settings()

    # --- movies ------------------------------------------------------------

    def list_movies(self, search="", status="all", speed="all", sort="added_desc"):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM movies WHERE source_present=1 OR output_path != ''").fetchall()
        items = [_movie_dict(r) for r in rows]
        if search:
            q = search.strip().lower()
            items = [
                m for m in items
                if q in m["title"].lower()
                or q in str(m["year"])
                or any(q in g.lower() for g in (m.get("genres") or []))
            ]
        if status and status != "all":
            if status == "abridged":
                items = [m for m in items if m["status"] == "completed"]
            elif status == "active":
                items = [m for m in items if m["status"] in ("queued", "encoding")]
            elif status == "skipped":
                items = [m for m in items if m["speed"] == "off"]
            else:
                items = [m for m in items if m["status"] == status]
        if speed and speed != "all":
            items = [m for m in items if m["speed"] == speed]

        if sort == "title":
            items.sort(key=lambda m: m["sort_title"].lower())
        elif sort == "digital_release_desc":
            items.sort(
                key=lambda m: (bool(m.get("digital_release")), m.get("digital_release") or "", m["sort_title"].lower()),
                reverse=True,
            )
        elif sort == "digital_release_asc":
            items.sort(
                key=lambda m: (not bool(m.get("digital_release")), m.get("digital_release") or "9999", m["sort_title"].lower())
            )
        elif sort == "ml_desc":
            items.sort(
                key=lambda m: (
                    m.get("ml_prediction") is not None or m.get("ml_user_rating") is not None,
                    m.get("ml_prediction") if m.get("ml_prediction") is not None else (m.get("ml_user_rating") or -1.0),
                    m["sort_title"].lower(),
                ),
                reverse=True,
            )
        elif sort == "ml_asc":
            items.sort(
                key=lambda m: (
                    m.get("ml_prediction") is None and m.get("ml_user_rating") is None,
                    m.get("ml_prediction") if m.get("ml_prediction") is not None else (m.get("ml_user_rating") or 99.0),
                    m["sort_title"].lower(),
                )
            )
        elif sort == "imdb_desc":
            items.sort(
                key=lambda m: (
                    m.get("imdb_rating") is not None,
                    m.get("imdb_rating") or -1.0,
                    m.get("imdb_votes") or 0,
                    m["sort_title"].lower(),
                ),
                reverse=True,
            )
        elif sort == "rt_desc":
            items.sort(
                key=lambda m: (
                    m.get("rt_critics") is not None or m.get("rt_audience") is not None,
                    m.get("rt_critics") if m.get("rt_critics") is not None else (m.get("rt_audience") if m.get("rt_audience") is not None else -1),
                    m["sort_title"].lower(),
                ),
                reverse=True,
            )
        elif sort == "year_desc":
            items.sort(key=lambda m: (m["year"] or 0, m["sort_title"].lower()), reverse=True)
        elif sort == "runtime_desc":
            items.sort(key=lambda m: (m["runtime_min"] or 0), reverse=True)
        elif sort == "savings_desc":
            items.sort(key=lambda m: (m["saved_min"] if m["saved_min"] is not None else -1), reverse=True)
        else:
            items.sort(key=lambda m: m.get("source_date_added") or "", reverse=True)
        return items

    def get_movie(self, tmdb_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM movies WHERE tmdb_id=?", (tmdb_id,)).fetchone()
            return _movie_dict(row) if row else None

    def upsert_movie(self, data):
        now = time.time()
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM movies WHERE tmdb_id=?", (data["tmdb_id"],)
            ).fetchone()
            if existing is None:
                cols = {
                    "tmdb_id": data["tmdb_id"],
                    "source_id": data["source_id"],
                    "imdb_id": data.get("imdb_id", ""),
                    "title": data["title"],
                    "sort_title": data.get("sort_title") or data["title"],
                    "year": data.get("year", 0),
                    "overview": data.get("overview", ""),
                    "runtime_min": data.get("runtime_min", 0),
                    "genres_json": json.dumps(data.get("genres", [])),
                    "rating": data.get("rating", 0),
                    "imdb_rating": data.get("imdb_rating"),
                    "imdb_votes": data.get("imdb_votes", 0),
                    "rt_critics": data.get("rt_critics"),
                    "studio": data.get("studio", ""),
                    "certification": data.get("certification", ""),
                    "original_language": data.get("original_language", ""),
                    "digital_release": data.get("digital_release", ""),
                    "poster_url": data.get("poster_url", ""),
                    "fanart_url": data.get("fanart_url", ""),
                    "source_file_id": data.get("source_file_id"),
                    "source_path": data.get("source_path", ""),
                    "source_rel_path": data.get("source_rel_path", ""),
                    "source_folder": data.get("source_folder", ""),
                    "source_size": data.get("source_size", 0),
                    "source_quality": data.get("source_quality", ""),
                    "source_scene_name": data.get("source_scene_name", ""),
                    "source_release_group": data.get("source_release_group", ""),
                    "source_date_added": data.get("source_date_added", ""),
                    "source_present": 1,
                    "speed": data.get("speed", "heavy"),
                    "speed_manual": 1 if data.get("speed_manual") else 0,
                    "lang_override": data.get("lang_override"),
                    "status": data.get("status", "skipped" if data.get("speed") == "off" else "idle"),
                    "output_path": data.get("output_path", ""),
                    "output_size": data.get("output_size", 0),
                    "output_speed": data.get("output_speed", ""),
                    "abridged_source_file_id": data.get("abridged_source_file_id"),
                    "abridged_runtime_min": data.get("abridged_runtime_min"),
                    "runtimes_json": json.dumps(data["runtimes"]) if data.get("runtimes") else None,
                    "updated_at": now,
                }
                keys = list(cols.keys())
                placeholders = ",".join("?" for _ in keys)
                self._conn.execute(
                    f"INSERT INTO movies ({','.join(keys)}) VALUES ({placeholders})",
                    [cols[k] for k in keys],
                )
            else:
                self._conn.execute(
                    """UPDATE movies SET
                        source_id=?, imdb_id=?, title=?, sort_title=?, year=?, overview=?,
                        runtime_min=?, genres_json=?, rating=?,
                        imdb_rating=COALESCE(?, imdb_rating),
                        imdb_votes=CASE WHEN ? > 0 THEN ? ELSE imdb_votes END,
                        rt_critics=COALESCE(rt_critics, ?),
                        studio=?, certification=?,
                        original_language=?, digital_release=?, poster_url=?, fanart_url=?,
                        source_file_id=?, source_path=?, source_rel_path=?, source_folder=?,
                        source_size=?, source_quality=?, source_scene_name=?,
                        source_release_group=?, source_date_added=?, source_present=1,
                        updated_at=?
                    WHERE tmdb_id=?""",
                    (
                        data["source_id"], data.get("imdb_id", ""), data["title"],
                        data.get("sort_title") or data["title"], data.get("year", 0),
                        data.get("overview", ""), data.get("runtime_min", 0),
                        json.dumps(data.get("genres", [])), data.get("rating", 0),
                        data.get("imdb_rating"),
                        int(data.get("imdb_votes") or 0), int(data.get("imdb_votes") or 0),
                        data.get("rt_critics"),
                        data.get("studio", ""), data.get("certification", ""),
                        data.get("original_language", ""), data.get("digital_release", ""),
                        data.get("poster_url", ""),
                        data.get("fanart_url", ""), data.get("source_file_id"),
                        data.get("source_path", ""), data.get("source_rel_path", ""),
                        data.get("source_folder", ""), data.get("source_size", 0),
                        data.get("source_quality", ""), data.get("source_scene_name", ""),
                        data.get("source_release_group", ""), data.get("source_date_added", ""),
                        now, data["tmdb_id"],
                    ),
                )
            self._conn.commit()
        return self.get_movie(data["tmdb_id"])

    def update_movie(self, tmdb_id, **fields):
        if not fields:
            return self.get_movie(tmdb_id)
        if "runtimes" in fields:
            val = fields.pop("runtimes")
            fields["runtimes_json"] = json.dumps(val) if val is not None else None
        if "timeline" in fields:
            val = fields.pop("timeline")
            fields["timeline_json"] = json.dumps(val) if val is not None else None
        if "embed_subs" in fields and fields["embed_subs"] is not None:
            fields["embed_subs"] = 1 if fields["embed_subs"] else 0
        if "burn_subs" in fields and fields["burn_subs"] is not None:
            fields["burn_subs"] = 1 if fields["burn_subs"] else 0
        if "speed_manual" in fields and fields["speed_manual"] is not None:
            fields["speed_manual"] = 1 if fields["speed_manual"] else 0
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE movies SET {sets} WHERE tmdb_id=?",
                list(fields.values()) + [tmdb_id],
            )
            self._conn.commit()
        return self.get_movie(tmdb_id)

    def mark_missing_movies(self, present_tmdb_ids):
        with self._lock:
            rows = self._conn.execute("SELECT tmdb_id, output_path FROM movies WHERE source_present=1").fetchall()
            removed = []
            for r in rows:
                if r["tmdb_id"] not in present_tmdb_ids:
                    self._conn.execute("UPDATE movies SET source_present=0 WHERE tmdb_id=?", (r["tmdb_id"],))
                    removed.append(dict(r))
            self._conn.commit()
            return removed

    def delete_movie(self, tmdb_id):
        with self._lock:
            self._conn.execute("DELETE FROM movies WHERE tmdb_id=?", (int(tmdb_id),))
            self._conn.commit()

    # --- series, seasons & episode files -----------------------------------

    def list_series(self, search="", status="all", speed="all", sort="title"):
        with self._lock:
            s_rows = self._conn.execute(
                "SELECT * FROM series WHERE source_present=1"
            ).fetchall()
            ep_rows = self._conn.execute(
                "SELECT * FROM episode_files WHERE source_present=1 OR output_path != ''"
            ).fetchall()
            season_rows = self._conn.execute("SELECT * FROM seasons").fetchall()

        season_map = {(r["tvdb_id"], r["season_number"]): r["speed_override"] for r in season_rows}
        ep_by_series = {}
        for r in ep_rows:
            ep_by_series.setdefault(r["tvdb_id"], []).append(r)

        out = []
        for s in s_rows:
            d = dict(s)
            d["genres"] = _loads(d.pop("genres_json", "[]"), [])
            d["auto_abridge"] = bool(d.get("auto_abridge"))
            d["source_present"] = bool(d.get("source_present"))
            d["rt_certified"] = bool(d.get("rt_certified"))
            eps = [
                _episode_dict(er, d["speed"], season_map.get((d["tvdb_id"], er["season_number"])))
                for er in ep_by_series.get(d["tvdb_id"], [])
            ]
            d["episode_count"] = len(eps)
            d["abridged_count"] = sum(1 for e in eps if e["status"] == "completed")
            d["queued_count"] = sum(1 for e in eps if e["status"] in ("queued", "encoding"))
            d["failed_count"] = sum(1 for e in eps if e["status"] == "failed")
            d["saved_min"] = round(sum(e["saved_min"] or 0.0 for e in eps), 1)
            d["output_size"] = sum(e["output_size"] or 0 for e in eps)
            d["season_count"] = len({e["season_number"] for e in eps})
            out.append(d)

        if search:
            q = search.strip().lower()
            out = [
                s for s in out
                if q in s["title"].lower()
                or q in str(s["year"])
                or any(q in g.lower() for g in (s.get("genres") or []))
            ]
        if status and status != "all":
            if status == "abridged":
                out = [s for s in out if s["abridged_count"] > 0]
            elif status == "active":
                out = [s for s in out if s["queued_count"] > 0]
            elif status == "failed":
                out = [s for s in out if s["failed_count"] > 0]
            elif status == "skipped":
                out = [s for s in out if s["speed"] == "off"]
        if speed and speed != "all":
            out = [s for s in out if s["speed"] == speed]

        if sort == "savings_desc":
            out.sort(key=lambda s: s["saved_min"], reverse=True)
        elif sort == "episodes_desc":
            out.sort(key=lambda s: s["episode_count"], reverse=True)
        elif sort == "ml_desc":
            items.sort(
                key=lambda m: (
                    m.get("ml_prediction") is not None or m.get("ml_user_rating") is not None,
                    m.get("ml_prediction") if m.get("ml_prediction") is not None else (m.get("ml_user_rating") or -1.0),
                    m["sort_title"].lower(),
                ),
                reverse=True,
            )
        elif sort == "ml_asc":
            items.sort(
                key=lambda m: (
                    m.get("ml_prediction") is None and m.get("ml_user_rating") is None,
                    m.get("ml_prediction") if m.get("ml_prediction") is not None else (m.get("ml_user_rating") or 99.0),
                    m["sort_title"].lower(),
                )
            )
        elif sort == "imdb_desc":
            out.sort(
                key=lambda s: (
                    s.get("imdb_rating") is not None,
                    s.get("imdb_rating") or -1.0,
                    s.get("imdb_votes") or 0,
                    s["sort_title"].lower(),
                ),
                reverse=True,
            )
        elif sort == "rt_desc":
            out.sort(
                key=lambda s: (
                    s.get("rt_critics") is not None or s.get("rt_audience") is not None,
                    s.get("rt_critics") if s.get("rt_critics") is not None else (s.get("rt_audience") if s.get("rt_audience") is not None else -1),
                    s["sort_title"].lower(),
                ),
                reverse=True,
            )
        elif sort == "year_desc":
            out.sort(key=lambda s: (s["year"] or 0, s["sort_title"].lower()), reverse=True)
        else:
            out.sort(key=lambda s: s["sort_title"].lower())
        return out

    def get_series_detail(self, tvdb_id):
        with self._lock:
            s_row = self._conn.execute("SELECT * FROM series WHERE tvdb_id=?", (tvdb_id,)).fetchone()
            if s_row is None:
                return None
            ep_rows = self._conn.execute(
                "SELECT * FROM episode_files WHERE tvdb_id=? AND (source_present=1 OR output_path != '') "
                "ORDER BY season_number ASC, source_file_id ASC",
                (tvdb_id,),
            ).fetchall()
            season_rows = self._conn.execute(
                "SELECT * FROM seasons WHERE tvdb_id=?", (tvdb_id,)
            ).fetchall()

        d = dict(s_row)
        d["genres"] = _loads(d.pop("genres_json", "[]"), [])
        d["auto_abridge"] = bool(d.get("auto_abridge"))
        d["source_present"] = bool(d.get("source_present"))
        d["rt_certified"] = bool(d.get("rt_certified"))
        season_overrides = {r["season_number"]: r["speed_override"] for r in season_rows}

        seasons_by_num = {}
        for er in ep_rows:
            snum = er["season_number"]
            ep = _episode_dict(er, d["speed"], season_overrides.get(snum))
            seasons_by_num.setdefault(snum, []).append(ep)

        seasons_list = []
        for snum in sorted(seasons_by_num.keys()):
            eps = seasons_by_num[snum]
            eps.sort(key=lambda e: (e["episode_numbers"][0] if e["episode_numbers"] else 0, e["source_file_id"]))
            seasons_list.append({
                "season_number": snum,
                "speed_override": season_overrides.get(snum),
                "effective_speed": season_overrides.get(snum) or d["speed"],
                "episode_count": len(eps),
                "abridged_count": sum(1 for e in eps if e["status"] == "completed"),
                "queued_count": sum(1 for e in eps if e["status"] in ("queued", "encoding")),
                "failed_count": sum(1 for e in eps if e["status"] == "failed"),
                "saved_min": round(sum(e["saved_min"] or 0.0 for e in eps), 1),
                "episodes": eps,
            })

        d["seasons"] = seasons_list
        d["episode_count"] = sum(s["episode_count"] for s in seasons_list)
        d["abridged_count"] = sum(s["abridged_count"] for s in seasons_list)
        d["saved_min"] = round(sum(s["saved_min"] for s in seasons_list), 1)
        return d

    def upsert_series(self, data):
        now = time.time()
        with self._lock:
            existing = self._conn.execute("SELECT tvdb_id FROM series WHERE tvdb_id=?", (data["tvdb_id"],)).fetchone()
            if existing is None:
                self._conn.execute(
                    """INSERT INTO series (
                        tvdb_id, source_id, imdb_id, title, sort_title, year, overview,
                        runtime_min, genres_json, network, rating, imdb_rating, imdb_votes,
                        original_language, poster_url, fanart_url, source_path, source_folder,
                        source_present, speed, auto_abridge, lang_override, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                    (
                        data["tvdb_id"], data["source_id"], data.get("imdb_id", ""),
                        data["title"], data.get("sort_title") or data["title"],
                        data.get("year", 0), data.get("overview", ""), data.get("runtime_min", 0),
                        json.dumps(data.get("genres", [])), data.get("network", ""),
                        data.get("rating", 0), data.get("imdb_rating"), int(data.get("imdb_votes") or 0),
                        data.get("original_language", ""),
                        data.get("poster_url", ""), data.get("fanart_url", ""),
                        data.get("source_path", ""), data.get("source_folder", ""),
                        data.get("speed", "heavy"), 1 if data.get("auto_abridge", True) else 0,
                        data.get("lang_override"), now,
                    ),
                )
            else:
                self._conn.execute(
                    """UPDATE series SET
                        source_id=?, imdb_id=?, title=?, sort_title=?, year=?, overview=?,
                        runtime_min=?, genres_json=?, network=?, rating=?,
                        imdb_rating=COALESCE(?, imdb_rating),
                        imdb_votes=CASE WHEN ? > 0 THEN ? ELSE imdb_votes END,
                        original_language=?,
                        poster_url=?, fanart_url=?, source_path=?, source_folder=?,
                        source_present=1, updated_at=?
                    WHERE tvdb_id=?""",
                    (
                        data["source_id"], data.get("imdb_id", ""), data["title"],
                        data.get("sort_title") or data["title"], data.get("year", 0),
                        data.get("overview", ""), data.get("runtime_min", 0),
                        json.dumps(data.get("genres", [])), data.get("network", ""),
                        data.get("rating", 0),
                        data.get("imdb_rating"),
                        int(data.get("imdb_votes") or 0), int(data.get("imdb_votes") or 0),
                        data.get("original_language", ""),
                        data.get("poster_url", ""), data.get("fanart_url", ""),
                        data.get("source_path", ""), data.get("source_folder", ""),
                        now, data["tvdb_id"],
                    ),
                )
            self._conn.commit()
        return self.get_series_detail(data["tvdb_id"])

    def update_series(self, tvdb_id, **fields):
        if "auto_abridge" in fields:
            fields["auto_abridge"] = 1 if fields["auto_abridge"] else 0
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(f"UPDATE series SET {sets} WHERE tvdb_id=?", list(fields.values()) + [tvdb_id])
            self._conn.commit()
        return self.get_series_detail(tvdb_id)

    def set_season_speed(self, tvdb_id, season_number, speed_override):
        with self._lock:
            if speed_override is None or speed_override == "inherit":
                self._conn.execute(
                    "DELETE FROM seasons WHERE tvdb_id=? AND season_number=?",
                    (tvdb_id, season_number),
                )
            else:
                self._conn.execute(
                    "INSERT INTO seasons (tvdb_id, season_number, speed_override) VALUES (?, ?, ?) "
                    "ON CONFLICT(tvdb_id, season_number) DO UPDATE SET speed_override=excluded.speed_override",
                    (tvdb_id, season_number, speed_override),
                )
            self._conn.commit()

    def get_episode_file(self, source_file_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM episode_files WHERE source_file_id=?", (source_file_id,)
            ).fetchone()
            if row is None:
                return None
            s_row = self._conn.execute("SELECT speed FROM series WHERE tvdb_id=?", (row["tvdb_id"],)).fetchone()
            sea_row = self._conn.execute(
                "SELECT speed_override FROM seasons WHERE tvdb_id=? AND season_number=?",
                (row["tvdb_id"], row["season_number"]),
            ).fetchone()
            return _episode_dict(
                row,
                s_row["speed"] if s_row else "heavy",
                sea_row["speed_override"] if sea_row else None,
            )

    def upsert_episode_file(self, data):
        now = time.time()
        with self._lock:
            existing = self._conn.execute(
                "SELECT source_file_id FROM episode_files WHERE source_file_id=?",
                (data["source_file_id"],),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """INSERT INTO episode_files (
                        source_file_id, tvdb_id, season_number, episode_numbers_json,
                        episode_title, episode_overview, air_date, runtime_min,
                        source_path, source_rel_path, source_size, source_quality,
                        source_scene_name, source_release_group, source_date_added,
                        source_present, speed_override, status, output_path, output_size,
                        output_speed, abridged_source_file_id, abridged_runtime_min, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        data["source_file_id"], data["tvdb_id"], data["season_number"],
                        json.dumps(data.get("episode_numbers", [])),
                        data.get("episode_title", ""), data.get("episode_overview", ""),
                        data.get("air_date", ""), data.get("runtime_min", 0),
                        data["source_path"], data["source_rel_path"],
                        data.get("source_size", 0), data.get("source_quality", ""),
                        data.get("source_scene_name", ""), data.get("source_release_group", ""),
                        data.get("source_date_added", ""),
                        data.get("speed_override"), data.get("status", "idle"),
                        data.get("output_path", ""), data.get("output_size", 0),
                        data.get("output_speed", ""), data.get("abridged_source_file_id"),
                        data.get("abridged_runtime_min"), now,
                    ),
                )
            else:
                self._conn.execute(
                    """UPDATE episode_files SET
                        tvdb_id=?, season_number=?, episode_numbers_json=?,
                        episode_title=?, episode_overview=?, air_date=?, runtime_min=?,
                        source_path=?, source_rel_path=?, source_size=?, source_quality=?,
                        source_scene_name=?, source_release_group=?, source_date_added=?,
                        source_present=1, updated_at=?
                    WHERE source_file_id=?""",
                    (
                        data["tvdb_id"], data["season_number"],
                        json.dumps(data.get("episode_numbers", [])),
                        data.get("episode_title", ""), data.get("episode_overview", ""),
                        data.get("air_date", ""), data.get("runtime_min", 0),
                        data["source_path"], data["source_rel_path"],
                        data.get("source_size", 0), data.get("source_quality", ""),
                        data.get("source_scene_name", ""), data.get("source_release_group", ""),
                        data.get("source_date_added", ""), now, data["source_file_id"],
                    ),
                )
            self._conn.commit()
        return self.get_episode_file(data["source_file_id"])

    def update_episode_file(self, source_file_id, **fields):
        if "runtimes" in fields:
            val = fields.pop("runtimes")
            fields["runtimes_json"] = json.dumps(val) if val is not None else None
        if "timeline" in fields:
            val = fields.pop("timeline")
            fields["timeline_json"] = json.dumps(val) if val is not None else None
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE episode_files SET {sets} WHERE source_file_id=?",
                list(fields.values()) + [source_file_id],
            )
            self._conn.commit()
        return self.get_episode_file(source_file_id)

    def mark_missing_episodes(self, tvdb_id, present_file_ids):
        with self._lock:
            rows = self._conn.execute(
                "SELECT source_file_id, output_path FROM episode_files WHERE tvdb_id=? AND source_present=1",
                (tvdb_id,),
            ).fetchall()
            removed = []
            for r in rows:
                if r["source_file_id"] not in present_file_ids:
                    self._conn.execute(
                        "UPDATE episode_files SET source_present=0 WHERE source_file_id=?",
                        (r["source_file_id"],),
                    )
                    removed.append(dict(r))
            self._conn.commit()
            return removed

    def mark_missing_series(self, present_tvdb_ids):
        with self._lock:
            rows = self._conn.execute("SELECT tvdb_id FROM series WHERE source_present=1").fetchall()
            for r in rows:
                if r["tvdb_id"] not in present_tvdb_ids:
                    self._conn.execute("UPDATE series SET source_present=0 WHERE tvdb_id=?", (r["tvdb_id"],))
            self._conn.commit()

    # --- jobs --------------------------------------------------------------

    def enqueue_job(self, data, replace_running=False):
        """Adds a job unless a matching queued/encoding job for the same
        (media_type, media_key, job_type) already exists.
        If a queued job exists, updates it in place.
        If an encoding job exists with a different speed/target (or replace_running=True),
        enqueues the new job so the caller can cancel the running one and immediately replace it."""
        now = time.time()
        job_type = data.get("job_type") or "encode"
        with self._lock:
            queued = self._conn.execute(
                "SELECT * FROM jobs WHERE media_type=? AND media_key=? AND job_type=? AND status='queued' LIMIT 1",
                (data["media_type"], str(data["media_key"]), job_type),
            ).fetchone()
            if queued is not None:
                self._conn.execute(
                    "UPDATE jobs SET subtitle=?, speed=?, target_path=?, lang=?, audio_track=?, sub_track=?, "
                    "embed_subs=?, burn_subs=?, cross_lang=?, purge_cache=?, extra_args_json=?, source_path=?, source_size=?, "
                    "priority=MAX(priority, ?) WHERE id=?",
                    (
                        data.get("subtitle", queued["subtitle"]),
                        data.get("speed", "heavy"), data.get("target_path", ""), data.get("lang", ""),
                        data.get("audio_track"), data.get("sub_track"),
                        1 if data.get("embed_subs", True) else 0,
                        1 if data.get("burn_subs", False) else 0,
                        1 if data.get("cross_lang", True) else 0,
                        1 if data.get("purge_cache", False) else 0,
                        json.dumps(data.get("extra_args", [])),
                        data["source_path"], data.get("source_size", 0),
                        data.get("priority", 0),
                        queued["id"],
                    ),
                )
                self._conn.commit()
                return self.get_job(queued["id"])

            running = self._conn.execute(
                "SELECT * FROM jobs WHERE media_type=? AND media_key=? AND job_type=? AND status='encoding' LIMIT 1",
                (data["media_type"], str(data["media_key"]), job_type),
            ).fetchone()
            if running is not None and not replace_running:
                same_params = (
                    running["speed"] == data.get("speed", "heavy")
                    and running["target_path"] == data.get("target_path", "")
                    and running["lang"] == data.get("lang", "")
                    and running["audio_track"] == data.get("audio_track")
                    and running["sub_track"] == data.get("sub_track")
                    and bool(running["embed_subs"]) == bool(data.get("embed_subs", True))
                    and bool(running["burn_subs"]) == bool(data.get("burn_subs", False))
                )
                if same_params:
                    return self.get_job(running["id"])

            cur = self._conn.execute(
                """INSERT INTO jobs (
                    job_type, media_type, media_key, title, subtitle, poster_url,
                    source_path, target_path, speed, lang, audio_track, sub_track,
                    embed_subs, burn_subs, cross_lang, purge_cache, extra_args_json,
                    status, phase, percentage, source_size, priority, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 'queued', 0.0, ?, ?, ?)""",
                (
                    job_type, data["media_type"], str(data["media_key"]), data["title"],
                    data.get("subtitle", ""), data.get("poster_url", ""),
                    data["source_path"], data.get("target_path", ""), data.get("speed", "heavy"),
                    data.get("lang", ""),
                    data.get("audio_track"), data.get("sub_track"),
                    1 if data.get("embed_subs", True) else 0,
                    1 if data.get("burn_subs", False) else 0,
                    1 if data.get("cross_lang", True) else 0,
                    1 if data.get("purge_cache", False) else 0,
                    json.dumps(data.get("extra_args", [])),
                    data.get("source_size", 0), data.get("priority", 0), now,
                ),
            )
            self._conn.commit()
            return self.get_job(cur.lastrowid)

    def has_queued_job(self, media_type, media_key, job_type="encode"):
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM jobs WHERE media_type=? AND media_key=? AND job_type=? AND status='queued' LIMIT 1",
                (media_type, str(media_key), job_type),
            ).fetchone()
            return row is not None

    def get_job(self, job_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return _job_dict(row) if row else None

    def next_queued_job(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, created_at ASC LIMIT 1"
            ).fetchone()
            return _job_dict(row) if row else None

    def update_job(self, job_id, **fields):
        if "runtimes" in fields:
            val = fields.pop("runtimes")
            fields["runtimes_json"] = json.dumps(val) if val is not None else None
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(f"UPDATE jobs SET {sets} WHERE id=?", list(fields.values()) + [job_id])
            self._conn.commit()
        return self.get_job(job_id)

    def list_jobs(self, limit_history=100):
        with self._lock:
            active = self._conn.execute(
                "SELECT * FROM jobs WHERE status='encoding' ORDER BY started_at ASC"
            ).fetchall()
            queued = self._conn.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, created_at ASC"
            ).fetchall()
            history = self._conn.execute(
                "SELECT * FROM jobs WHERE status IN ('completed', 'failed', 'cancelled') "
                "ORDER BY finished_at DESC, id DESC LIMIT ?",
                (limit_history,),
            ).fetchall()
        return {
            "active": [_job_dict(r) for r in active],
            "queued": [_job_dict(r) for r in queued],
            "history": [_job_dict(r) for r in history],
        }

    def list_media_jobs(self, media_type, media_key, limit=20):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE media_type=? AND media_key=? ORDER BY id DESC LIMIT ?",
                (media_type, str(media_key), limit),
            ).fetchall()
        return [_job_dict(r) for r in rows]

    def cancel_queued_for_media(self, media_type, media_key, job_type="encode"):
        now = time.time()
        with self._lock:
            if job_type:
                self._conn.execute(
                    "UPDATE jobs SET status='cancelled', finished_at=? "
                    "WHERE media_type=? AND media_key=? AND job_type=? AND status='queued'",
                    (now, media_type, str(media_key), job_type),
                )
            else:
                self._conn.execute(
                    "UPDATE jobs SET status='cancelled', finished_at=? "
                    "WHERE media_type=? AND media_key=? AND status='queued'",
                    (now, media_type, str(media_key)),
                )
            self._conn.commit()

    def prioritize_job(self, job_id):
        with self._lock:
            row = self._conn.execute("SELECT MAX(priority) AS m FROM jobs WHERE status='queued'").fetchone()
            top = (row["m"] or 0) + 1
            self._conn.execute("UPDATE jobs SET priority=? WHERE id=? AND status='queued'", (top, job_id))
            self._conn.commit()
        return self.get_job(job_id)

    def delete_job(self, job_id):
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM jobs WHERE id=? AND status IN ('completed', 'failed', 'cancelled')",
                (job_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def clear_history(self):
        with self._lock:
            self._conn.execute("DELETE FROM jobs WHERE status IN ('completed', 'failed', 'cancelled')")
            self._conn.commit()

    # --- probe cache -------------------------------------------------------

    def get_probe_cache(self, path, mtime, size):
        with self._lock:
            row = self._conn.execute(
                "SELECT result_json FROM probe_cache WHERE path=? AND mtime=? AND size=?",
                (path, mtime, size),
            ).fetchone()
            return _loads(row["result_json"]) if row else None

    def set_probe_cache(self, path, mtime, size, result):
        with self._lock:
            self._conn.execute(
                "INSERT INTO probe_cache (path, mtime, size, result_json, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
                "result_json=excluded.result_json, updated_at=excluded.updated_at",
                (path, mtime, size, json.dumps(result), time.time()),
            )
            self._conn.commit()

    # --- stats -------------------------------------------------------------

    def get_stats(self):
        with self._lock:
            m_rows = self._conn.execute("SELECT * FROM movies WHERE source_present=1 OR output_path != ''").fetchall()
            e_rows = self._conn.execute("SELECT * FROM episode_files WHERE source_present=1 OR output_path != ''").fetchall()
            s_cnt = self._conn.execute("SELECT COUNT(*) AS c FROM series WHERE source_present=1").fetchone()["c"]
            q_cnt = self._conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status='queued'").fetchone()["c"]
            enc_cnt = self._conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status='encoding'").fetchone()["c"]
            fail_cnt = self._conn.execute(
                "SELECT COUNT(*) AS c FROM movies WHERE status='failed'"
            ).fetchone()["c"] + self._conn.execute(
                "SELECT COUNT(*) AS c FROM episode_files WHERE status='failed'"
            ).fetchone()["c"]

        movies = [_movie_dict(r) for r in m_rows]
        episodes = [_episode_dict(r) for r in e_rows]
        abridged_movies = [m for m in movies if m["status"] == "completed"]
        abridged_eps = [e for e in episodes if e["status"] == "completed"]

        saved_min = sum(m["saved_min"] or 0.0 for m in abridged_movies) + sum(
            e["saved_min"] or 0.0 for e in abridged_eps
        )
        output_bytes = sum(m["output_size"] or 0 for m in abridged_movies) + sum(
            e["output_size"] or 0 for e in abridged_eps
        )
        source_bytes_abridged = sum(m["source_size"] or 0 for m in abridged_movies) + sum(
            e["source_size"] or 0 for e in abridged_eps
        )
        return {
            "movies_total": len(movies),
            "movies_abridged": len(abridged_movies),
            "movies_skipped": sum(1 for m in movies if m["speed"] == "off"),
            "series_total": s_cnt,
            "episodes_total": len(episodes),
            "episodes_abridged": len(abridged_eps),
            "hours_saved": round(saved_min / 60.0, 1),
            "minutes_saved": round(saved_min, 1),
            "output_bytes": output_bytes,
            "source_bytes_abridged": source_bytes_abridged,
            "queue_count": q_cnt,
            "encoding_count": enc_cnt,
            "failed_count": fail_cnt,
        }
