"""
movielens.py -- Native MovieLens client for personalized movie rating predictions.

Reads session credentials (`ml4_session`) from a mounted cookies file
(default `/config/movielens_cookies.txt`, supporting Netscape cookies.txt,
Cookie-Editor JSON, or plain `ml4_session=...` text) and queries MovieLens's
JSON API (`/api/users/me` and `/api/movies/explore`).
"""
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ratings import compute_rating_ttl_seconds

MOVIELENS_BASE = "https://movielens.org/api"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:150.0) Gecko/20100101 Firefox/150.0"
REQUEST_DELAY_SEC = 1.5
MAX_PER_SYNC = 40
STATUS_CACHE_TTL = 300.0
RATE_LIMIT_COOLDOWN_SEC = 1800.0


def log(msg):
    print(f"[movielens] {msg}", flush=True)


def parse_session_cookie(raw_text):
    """Extract the `ml4_session` cookie value from any common cookies file format:
      1. Netscape cookies.txt (tab-separated, 7 columns)
      2. JSON cookie array or object (e.g. Cookie-Editor export)
      3. Plain text containing `ml4_session=<value>` or a single bare token line
    Returns the session value string, or None if not found.
    """
    if not raw_text:
        return None
    text = raw_text.strip()
    if not text:
        return None

    # 1. JSON format (list of cookie dicts or key/value dict)
    if text[0] in "[{":
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                if parsed.get("ml4_session"):
                    return str(parsed["ml4_session"]).strip()
                if parsed.get("name") == "ml4_session" and parsed.get("value"):
                    return str(parsed["value"]).strip()
            elif isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    if item.get("name") == "ml4_session" and item.get("value"):
                        domain = str(item.get("domain") or "")
                        if not domain or "movielens.org" in domain:
                            return str(item["value"]).strip()
        except ValueError:
            pass

    # 2. Netscape cookies.txt (tab-separated: domain, flag, path, secure, exp, name, value)
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split("\t")
        if len(parts) >= 7 and parts[5].strip() == "ml4_session":
            domain = parts[0].strip().lower()
            if "movielens.org" in domain or not domain:
                val = parts[6].strip()
                if val:
                    return val

    # 3. Inline `ml4_session=...` (e.g. Cookie header or KEY=VALUE file)
    m = re.search(r"ml4_session=([^\s;\"']+)", text)
    if m:
        return m.group(1).strip()

    # 4. Bare token on first non-comment line
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.fullmatch(r"[A-Za-z0-9._-]{16,256}", stripped):
            return stripped
        break

    return None


def _norm_title(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _norm_imdb(imdb_id):
    if not imdb_id:
        return ""
    s = str(imdb_id).strip().lower()
    if s.startswith("tt"):
        s = s[2:]
    return s.lstrip("0")


class MovieLensAuthError(Exception):
    pass


class MovieLensRateLimitError(Exception):
    pass


class MovieLensClient:
    def __init__(self, cookies_file):
        self.cookies_file = Path(cookies_file)
        self._lock = threading.Lock()
        self._cached_mtime = None
        self._cached_session = None
        self._status_cache = None
        self._status_checked_at = 0.0
        self._status_mtime = None

    def get_session(self):
        with self._lock:
            try:
                st = self.cookies_file.stat()
            except OSError:
                self._cached_mtime = None
                self._cached_session = None
                return None
            if st.st_mtime != self._cached_mtime:
                try:
                    raw = self.cookies_file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    return None
                self._cached_session = parse_session_cookie(raw)
                self._cached_mtime = st.st_mtime
            return self._cached_session

    def is_configured(self):
        return bool(self.get_session())

    def _get_json(self, path, params=None, referer="https://movielens.org/", timeout=15):
        sess = self.get_session()
        if not sess:
            raise MovieLensAuthError(f"No ml4_session cookie found in {self.cookies_file}")
        url = f"{MOVIELENS_BASE}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": referer,
                "Cookie": f"ml4_session={sess}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise MovieLensAuthError("MovieLens session cookie expired or invalid (HTTP %d)" % e.code) from e
            if e.code == 429 or e.code >= 500:
                raise MovieLensRateLimitError(f"MovieLens rate-limited or unavailable (HTTP {e.code})") from e
            raise RuntimeError(f"MovieLens HTTP {e.code}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"MovieLens unreachable: {e.reason}") from e

    def check_status(self, force=False):
        info = {
            "cookies_file": str(self.cookies_file),
            "configured": False,
            "connected": False,
            "username": "",
            "num_ratings": 0,
            "error": "",
        }
        try:
            cur_mtime = self.cookies_file.stat().st_mtime
        except OSError:
            return info

        with self._lock:
            if (
                not force
                and self._status_cache is not None
                and self._status_mtime == cur_mtime
                and (time.time() - self._status_checked_at) < STATUS_CACHE_TTL
            ):
                return dict(self._status_cache)

        if not self.get_session():
            info["error"] = "Cookies file exists but no ml4_session cookie was found."
            return info
        info["configured"] = True
        try:
            data = self._get_json("/users/me")
            if data.get("status") != "success":
                info["error"] = "MovieLens session not authenticated."
            else:
                payload = data.get("data") or {}
                acct = payload.get("account") or {}
                info["connected"] = True
                info["username"] = acct.get("userName") or acct.get("email") or "MovieLens User"
                info["num_ratings"] = int(payload.get("numRatings") or 0)
        except Exception as e:
            info["error"] = str(e)

        with self._lock:
            self._status_cache = dict(info)
            self._status_checked_at = time.time()
            self._status_mtime = cur_mtime
        return info

    def _pick_match(self, results, title, year, tmdb_id=None, imdb_id=None):
        if not results:
            return None
        # 1. Exact TMDB ID match
        if tmdb_id:
            for item in results:
                mv = item.get("movie") or {}
                if mv.get("tmdbMovieId") is not None and int(mv["tmdbMovieId"]) == int(tmdb_id):
                    return item
        # 2. Exact IMDb ID match
        target_imdb = _norm_imdb(imdb_id)
        if target_imdb:
            for item in results:
                mv = item.get("movie") or {}
                if _norm_imdb(mv.get("imdbMovieId")) == target_imdb:
                    return item
        # 3. Exact normalized title + matching year (or year +/- 1)
        nt = _norm_title(title)
        for item in results:
            mv = item.get("movie") or {}
            mv_year = int(mv.get("releaseYear") or 0) if str(mv.get("releaseYear") or "").isdigit() else 0
            if _norm_title(mv.get("title")) == nt or _norm_title(mv.get("originalTitle")) == nt:
                if not year or not mv_year or abs(mv_year - int(year)) <= 1:
                    return item
        # 4. Single hit for exact year query
        if len(results) == 1 and year:
            mv = results[0].get("movie") or {}
            mv_year = int(mv.get("releaseYear") or 0) if str(mv.get("releaseYear") or "").isdigit() else 0
            if mv_year == int(year):
                return results[0]
        return None

    def lookup_movie(self, title, year=0, tmdb_id=None, imdb_id=None, min_ratings=5):
        """Query MovieLens explore API for a movie and return its prediction dict,
        or None if no confident match was found."""
        base_params = {"q": title, "hasRated": "ignore", "hasHidden": "ignore"}
        params = dict(base_params)
        if year and int(year) > 1880:
            params["minYear"] = int(year) - 1
            params["maxYear"] = int(year) + 1
        referer = f"https://movielens.org/explore?{urllib.parse.urlencode(params)}"
        data = self._get_json("/movies/explore", params=params, referer=referer)
        results = (data.get("data") or {}).get("searchResults") or []
        hit = self._pick_match(results, title, year, tmdb_id=tmdb_id, imdb_id=imdb_id)

        # Retry without year window if TMDB/MovieLens release years differ by >1 year
        if hit is None and year and (tmdb_id or imdb_id):
            data = self._get_json("/movies/explore", params=base_params, referer="https://movielens.org/explore")
            results = (data.get("data") or {}).get("searchResults") or []
            hit = self._pick_match(results, title, 0, tmdb_id=tmdb_id, imdb_id=imdb_id)

        if hit is None:
            return None

        mv = hit.get("movie") or {}
        ud = hit.get("movieUserData") or {}
        num_ratings = int(mv.get("numRatings") or 0)
        raw_pred = ud.get("prediction")
        raw_user = ud.get("rating")
        prediction = (
            round(float(raw_pred), 2)
            if (raw_pred is not None and num_ratings >= int(min_ratings or 0))
            else None
        )
        user_rating = round(float(raw_user), 1) if raw_user is not None else None
        return {
            "ml_movie_id": int(mv.get("movieId") or hit.get("movieId") or 0) or None,
            "ml_prediction": prediction,
            "ml_user_rating": user_rating,
            "ml_num_ratings": num_ratings,
        }


class MovieLensSyncer:
    """Background throttled syncer that fills in MovieLens predictions for
    movies in SQLite without blocking Radarr/Sonarr sync."""

    def __init__(self, db, client, broadcaster=None, on_movie_updated=None):
        self.db = db
        self.client = client
        self.broadcaster = broadcaster
        self.on_movie_updated = on_movie_updated
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.syncing = False
        self.last_error = ""
        self.last_sync_at = None
        self._cooldown_until = 0.0

    def stop(self):
        self._stop.set()

    def trigger_async(self, force=False):
        if self.syncing or not self.client.is_configured():
            return False
        if not force and time.time() < self._cooldown_until:
            return False
        threading.Thread(target=self.sync_all, kwargs={"force": force}, daemon=True).start()
        return True

    def sync_movie(self, tmdb_id):
        movie = self.db.get_movie(tmdb_id)
        if not movie:
            return None
        settings = self.db.get_settings()
        min_ratings = int(settings.get("movielens_min_ratings") or 5)
        res = self.client.lookup_movie(
            movie["title"],
            movie.get("year") or 0,
            tmdb_id=movie["tmdb_id"],
            imdb_id=movie.get("imdb_id"),
            min_ratings=min_ratings,
        )
        now = time.time()
        if res is None:
            updated = self.db.update_movie(tmdb_id, ml_checked_at=now)
        else:
            updated = self.db.update_movie(
                tmdb_id,
                ml_movie_id=res["ml_movie_id"],
                ml_prediction=res["ml_prediction"],
                ml_user_rating=res["ml_user_rating"],
                ml_num_ratings=res["ml_num_ratings"],
                ml_checked_at=now,
            )
        if self.on_movie_updated:
            self.on_movie_updated(tmdb_id)
        if self.broadcaster:
            self.broadcaster.publish("library_updated", {"tmdb_id": tmdb_id})
        return updated

    def sync_all(self, force=False):
        if not self.client.is_configured():
            return {"status": "not_configured", "checked": 0, "updated": 0}
        if not self._lock.acquire(blocking=False):
            return {"status": "already_running", "checked": 0, "updated": 0}
        self.syncing = True
        self.last_error = ""
        checked = 0
        updated = 0
        try:
            settings = self.db.get_settings()
            min_ratings = int(settings.get("movielens_min_ratings") or 5)
            max_days = max(1, int(settings.get("movielens_refresh_days") or 30))
            now = time.time()

            movies = self.db.list_movies()
            todo = []
            for m in movies:
                if force:
                    todo.append(m)
                    continue
                checked_at = float(m.get("ml_checked_at") or 0)
                if checked_at <= 0:
                    todo.append(m)
                    continue
                ttl = compute_rating_ttl_seconds(
                    votes=m.get("ml_num_ratings") or 0,
                    release_date=m.get("digital_release") or "",
                    year=m.get("year") or 0,
                    has_score=m.get("ml_prediction") is not None,
                    scale="movielens",
                    max_days=max_days,
                    now=now,
                )
                if now - checked_at >= ttl:
                    todo.append(m)

            if not todo:
                self.last_sync_at = time.time()
                return {"status": "ok", "checked": 0, "updated": 0}

            # Prioritize unchecked & newest titles and cap per-pass bursts to stay
            # polite to GroupLens on large libraries.
            todo.sort(key=lambda m: (float(m.get("ml_checked_at") or 0), -(int(m.get("year") or 0))))
            if not force and len(todo) > MAX_PER_SYNC:
                log(f"Capping MovieLens pass to {MAX_PER_SYNC} of {len(todo)} pending movie(s) to stay polite.")
                todo = todo[:MAX_PER_SYNC]

            log(f"Fetching MovieLens predictions for {len(todo)} movie(s)...")
            for m in todo:
                if self._stop.is_set():
                    break
                try:
                    res = self.client.lookup_movie(
                        m["title"],
                        m.get("year") or 0,
                        tmdb_id=m["tmdb_id"],
                        imdb_id=m.get("imdb_id"),
                        min_ratings=min_ratings,
                    )
                    checked += 1
                    ts = time.time()
                    if res is None:
                        self.db.update_movie(m["tmdb_id"], ml_checked_at=ts)
                    else:
                        self.db.update_movie(
                            m["tmdb_id"],
                            ml_movie_id=res["ml_movie_id"],
                            ml_prediction=res["ml_prediction"],
                            ml_user_rating=res["ml_user_rating"],
                            ml_num_ratings=res["ml_num_ratings"],
                            ml_checked_at=ts,
                        )
                        if res["ml_prediction"] is not None or res["ml_user_rating"] is not None:
                            updated += 1
                    if self.on_movie_updated:
                        self.on_movie_updated(m["tmdb_id"])
                    if checked % 5 == 0 and self.broadcaster:
                        self.broadcaster.publish("library_updated", {})
                except MovieLensAuthError as e:
                    self.last_error = str(e)
                    self._cooldown_until = time.time() + RATE_LIMIT_COOLDOWN_SEC
                    log(f"[!] {e} -- aborting MovieLens sync.")
                    break
                except MovieLensRateLimitError as e:
                    self.last_error = str(e)
                    self._cooldown_until = time.time() + RATE_LIMIT_COOLDOWN_SEC
                    log(f"[!] {e} -- backing off for {int(RATE_LIMIT_COOLDOWN_SEC // 60)}m.")
                    break
                except Exception as e:
                    log(f"[!] MovieLens lookup failed for {m['title']}: {e}")
                self._stop.wait(REQUEST_DELAY_SEC)

            self.last_sync_at = time.time()
            log(f"Finished MovieLens sync: checked={checked}, matched={updated}.")
            if self.broadcaster:
                self.broadcaster.publish("library_updated", {})
            return {"status": "error" if self.last_error else "ok", "checked": checked, "updated": updated, "error": self.last_error}
        finally:
            self.syncing = False
            self._lock.release()
