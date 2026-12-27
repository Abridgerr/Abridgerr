"""
ratings.py -- Rotten Tomatoes lookup (via RT's public Algolia search index,
same mechanism used by Seerr/Overseerr) and adaptive vote/recency stability TTL
calculation shared with MovieLens.
"""
from datetime import datetime, timezone
from difflib import SequenceMatcher
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

RT_ALGOLIA_APP_ID = "79FRDP12PN"
RT_ALGOLIA_API_KEY = "175588f6e5f8319b27702e4cc4013561"
RT_ALGOLIA_URL = "https://79frdp12pn-dsn.algolia.net/1/indexes/*/queries"
REQUEST_DELAY_SEC = 0.8
MAX_PER_SYNC = 60
RATE_LIMIT_COOLDOWN_SEC = 1800.0


class RottenTomatoesRateLimitError(Exception):
    pass


def log(msg):
    print(f"[ratings] {msg}", flush=True)


def _age_days(release_date="", year=0, now=None):
    """Best-effort age in days from an ISO release date string or release year."""
    now_dt = datetime.fromtimestamp(now if now is not None else time.time(), tz=timezone.utc)
    if release_date:
        s = str(release_date).strip()
        try:
            # Handle YYYY-MM-DD or full ISO-8601
            if len(s) >= 10:
                dt = datetime.strptime(s[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                return (now_dt - dt).total_seconds() / 86400.0
        except ValueError:
            pass
    if year and int(year) > 1880:
        yr = int(year)
        if yr >= now_dt.year:
            return 0.0
        dt = datetime(yr, 7, 1, tzinfo=timezone.utc)
        return max(0.0, (now_dt - dt).total_seconds() / 86400.0)
    return 365.0


def compute_rating_ttl_seconds(
    *,
    votes=0,
    release_date="",
    year=0,
    has_score=True,
    scale="imdb",
    max_days=30,
    now=None,
):
    """Adaptive cache TTL based on both vote-count stability and release recency.

    Brand-new releases or low-vote titles (whose ratings are still converging)
    refresh frequently (12h-24h), while older high-vote titles settle up to
    `max_days` to stay polite to upstream services.

    `scale`:
      - "imdb": vote count thresholds calibrated for IMDb total votes
      - "movielens": vote count thresholds calibrated for MovieLens numRatings
    """
    max_hours = max(12.0, float(max_days or 30) * 24.0)
    age = _age_days(release_date=release_date, year=year, now=now)
    v = max(0, int(votes or 0))

    # 1. Recency cap (new releases shift quickly even as votes pour in)
    if age <= 14:
        recency_hours = 12.0 if not has_score else 24.0
    elif age <= 45:
        recency_hours = 24.0 if not has_score else 72.0
    elif age <= 120:
        recency_hours = 72.0 if not has_score else 168.0
    else:
        recency_hours = 168.0 if not has_score else max_hours

    # 2. Vote-count stability TTL (standard error shrinks ~ 1/sqrt(N))
    if not has_score:
        vote_hours = 24.0 if age <= 45 else 168.0
    elif scale == "movielens":
        if v < 30:
            vote_hours = 24.0
        elif v < 250:
            vote_hours = 72.0
        elif v < 2000:
            vote_hours = 168.0
        else:
            vote_hours = max_hours
    else:
        # IMDb / general public vote scale (used for Rotten Tomatoes stability too)
        if v < 1000:
            vote_hours = 24.0
        elif v < 15000:
            vote_hours = 72.0
        elif v < 100000:
            vote_hours = 168.0
        else:
            vote_hours = max_hours

    ttl_hours = min(vote_hours, recency_hours, max_hours)
    return ttl_hours * 3600.0


def _norm_title(s):
    return re.sub(r"[^\w ]+", "", (s or "").lower(), flags=re.UNICODE).strip()


def _title_similarity(a, b):
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio() * 0.4


def _best_rt_hit(hits, title, year=0):
    best_item = None
    best_score = 0.0
    yr = int(year or 0)
    for hit in hits or []:
        cand_titles = [hit.get("title") or ""]
        cand_titles += list(hit.get("aka") or [])
        cand_titles += list(hit.get("titles") or [])
        t_scores = [
            _title_similarity(ct, title) * (1.0 if i == 0 else 0.8)
            for i, ct in enumerate(cand_titles)
            if ct
        ]
        t_sc = max(t_scores) if t_scores else 0.0
        if t_sc <= 0.0:
            continue
        hit_year = hit.get("releaseYear")
        if yr and hit_year and str(hit_year).isdigit():
            y_sc = max(0.0, 1.0 - abs(int(hit_year) - yr) * 0.4)
        else:
            y_sc = 1.0 if not yr else 0.6
        has_rt = 1.0 if hit.get("rottenTomatoes") else 0.5
        total = t_sc * y_sc * has_rt
        if total > best_score:
            best_score = total
            best_item = hit
    return best_item if best_score >= 0.25 else None


class RottenTomatoesClient:
    def _query(self, title, media_type="movie", timeout=12):
        query_str = re.sub(r"\bthe\b ?", "", title or "", flags=re.IGNORECASE).strip() or (title or "")
        rt_type = "movie" if media_type == "movie" else "tv"
        filters = urllib.parse.quote(f'isEmsSearchable=1 AND type:"{rt_type}"')
        qs = urllib.parse.urlencode({
            "x-algolia-agent": "Algolia for JavaScript (4.14.3); Browser (lite)",
            "x-algolia-api-key": RT_ALGOLIA_API_KEY,
            "x-algolia-application-id": RT_ALGOLIA_APP_ID,
        })
        payload = json.dumps({
            "requests": [
                {
                    "indexName": "content_rt",
                    "query": query_str,
                    "params": f"filters={filters}&hitsPerPage=15",
                }
            ]
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{RT_ALGOLIA_URL}?{qs}",
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                raise RottenTomatoesRateLimitError(f"Rotten Tomatoes rate-limited or unavailable (HTTP {e.code})") from e
            raise RuntimeError(f"Rotten Tomatoes HTTP {e.code}") from e
        for r in data.get("results") or []:
            if r.get("index") == "content_rt":
                return r.get("hits") or []
        return []

    def lookup(self, title, year=0, media_type="movie"):
        hits = self._query(title, media_type=media_type)
        hit = _best_rt_hit(hits, title, year=year)
        if not hit:
            return None
        rt = hit.get("rottenTomatoes") or {}
        vanity = (hit.get("vanity") or "").strip()
        prefix = "m" if media_type == "movie" else "tv"
        url = f"https://www.rottentomatoes.com/{prefix}/{vanity}" if vanity else ""
        critics = rt.get("criticsScore")
        audience = rt.get("audienceScore")
        return {
            "rt_critics": int(critics) if critics is not None else None,
            "rt_audience": int(audience) if audience is not None else None,
            "rt_certified": bool(rt.get("certifiedFresh")),
            "rt_url": url,
        }


class RottenTomatoesSyncer:
    """Background throttled syncer filling Rotten Tomatoes critics/audience scores
    and direct RT URLs using adaptive vote/recency stability TTL."""

    def __init__(self, db, client, broadcaster=None, on_movie_updated=None):
        self.db = db
        self.client = client
        self.broadcaster = broadcaster
        self.on_movie_updated = on_movie_updated
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.syncing = False
        self._cooldown_until = 0.0

    def stop(self):
        self._stop.set()

    def trigger_async(self, force=False):
        if self.syncing:
            return False
        if not force and time.time() < self._cooldown_until:
            return False
        threading.Thread(target=self.sync_all, kwargs={"force": force}, daemon=True).start()
        return True

    def sync_movie(self, tmdb_id):
        m = self.db.get_movie(tmdb_id)
        if not m:
            return None
        res = self.client.lookup(m["title"], year=m.get("year") or 0, media_type="movie")
        now = time.time()
        if res is None:
            updated = self.db.update_movie(tmdb_id, rt_checked_at=now)
        else:
            # Preserve Radarr's critics score if Algolia returned None for critics
            critics = res["rt_critics"] if res["rt_critics"] is not None else m.get("rt_critics")
            updated = self.db.update_movie(
                tmdb_id,
                rt_critics=critics,
                rt_audience=res["rt_audience"],
                rt_certified=1 if res["rt_certified"] else 0,
                rt_url=res["rt_url"] or m.get("rt_url") or "",
                rt_checked_at=now,
            )
        if self.on_movie_updated:
            self.on_movie_updated(tmdb_id)
        if self.broadcaster:
            self.broadcaster.publish("library_updated", {"tmdb_id": tmdb_id})
        return updated

    def sync_series(self, tvdb_id):
        s = self.db.get_series_detail(tvdb_id)
        if not s:
            return None
        res = self.client.lookup(s["title"], year=s.get("year") or 0, media_type="tv")
        now = time.time()
        if res is None:
            updated = self.db.update_series(tvdb_id, rt_checked_at=now)
        else:
            updated = self.db.update_series(
                tvdb_id,
                rt_critics=res["rt_critics"],
                rt_audience=res["rt_audience"],
                rt_certified=1 if res["rt_certified"] else 0,
                rt_url=res["rt_url"] or s.get("rt_url") or "",
                rt_checked_at=now,
            )
        if self.broadcaster:
            self.broadcaster.publish("library_updated", {"tvdb_id": tvdb_id})
        return updated

    def sync_all(self, force=False):
        if not self._lock.acquire(blocking=False):
            return {"status": "already_running", "checked": 0}
        self.syncing = True
        checked = 0
        try:
            now = time.time()
            settings = self.db.get_settings()
            max_days = max(1, int(settings.get("movielens_refresh_days") or 30))

            todo_movies = []
            for m in self.db.list_movies():
                if force:
                    todo_movies.append(m)
                    continue
                checked_at = float(m.get("rt_checked_at") or 0)
                if checked_at <= 0:
                    todo_movies.append(m)
                    continue
                has_score = m.get("rt_critics") is not None or m.get("rt_audience") is not None
                ttl = compute_rating_ttl_seconds(
                    votes=m.get("imdb_votes") or 0,
                    release_date=m.get("digital_release") or "",
                    year=m.get("year") or 0,
                    has_score=has_score,
                    scale="imdb",
                    max_days=max_days,
                    now=now,
                )
                if now - checked_at >= ttl:
                    todo_movies.append(m)

            todo_series = []
            for s in self.db.list_series():
                if force:
                    todo_series.append(s)
                    continue
                checked_at = float(s.get("rt_checked_at") or 0)
                if checked_at <= 0:
                    todo_series.append(s)
                    continue
                has_score = s.get("rt_critics") is not None or s.get("rt_audience") is not None
                ttl = compute_rating_ttl_seconds(
                    votes=s.get("imdb_votes") or 0,
                    year=s.get("year") or 0,
                    has_score=has_score,
                    scale="imdb",
                    max_days=max_days,
                    now=now,
                )
                if now - checked_at >= ttl:
                    todo_series.append(s)

            if not todo_movies and not todo_series:
                return {"status": "ok", "checked": 0}

            todo_movies.sort(key=lambda m: float(m.get("rt_checked_at") or 0))
            todo_series.sort(key=lambda s: float(s.get("rt_checked_at") or 0))
            if not force and len(todo_movies) + len(todo_series) > MAX_PER_SYNC:
                budget = MAX_PER_SYNC
                todo_movies = todo_movies[:budget]
                budget = max(0, budget - len(todo_movies))
                todo_series = todo_series[:budget]
                log(f"Capping Rotten Tomatoes pass to {len(todo_movies)} movie(s) and {len(todo_series)} show(s).")

            log(f"Fetching Rotten Tomatoes ratings for {len(todo_movies)} movie(s) and {len(todo_series)} show(s)...")
            rate_limited = False
            for m in todo_movies:
                if self._stop.is_set():
                    break
                try:
                    self.sync_movie(m["tmdb_id"])
                    checked += 1
                except RottenTomatoesRateLimitError as e:
                    self._cooldown_until = time.time() + RATE_LIMIT_COOLDOWN_SEC
                    log(f"[!] {e} -- backing off for {int(RATE_LIMIT_COOLDOWN_SEC // 60)}m.")
                    rate_limited = True
                    break
                except Exception as e:
                    log(f"[!] RT lookup failed for movie {m['title']}: {e}")
                self._stop.wait(REQUEST_DELAY_SEC)

            if not rate_limited:
                for s in todo_series:
                    if self._stop.is_set():
                        break
                    try:
                        self.sync_series(s["tvdb_id"])
                        checked += 1
                    except RottenTomatoesRateLimitError as e:
                        self._cooldown_until = time.time() + RATE_LIMIT_COOLDOWN_SEC
                        log(f"[!] {e} -- backing off for {int(RATE_LIMIT_COOLDOWN_SEC // 60)}m.")
                        break
                    except Exception as e:
                        log(f"[!] RT lookup failed for show {s['title']}: {e}")
                    self._stop.wait(REQUEST_DELAY_SEC)

            log(f"Finished Rotten Tomatoes sync: checked={checked}.")
            if self.broadcaster:
                self.broadcaster.publish("library_updated", {})
            return {"status": "ok", "checked": checked}
        finally:
            self.syncing = False
            self._lock.release()
