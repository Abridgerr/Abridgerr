"""
rules.py -- Ordered first-match-wins auto-speed rule engine for movies.

Each rule dict has the shape:
    {
        "id": "rule-1",
        "enabled": True,
        "field": "movielens" | "imdb" | "rt_critics" | "rt_audience" | "genre" | "runtime_min" | "busy_gap_min",
        "op": "gte" | "gt" | "lte" | "lt" | "contains",
        "value": 7.0 | "Horror",
        "speed": "off" | "original" | "light" | "medium" | "heavy",
    }

MovieLens scores are evaluated on the normalized 0-10 scale (2 * ml_prediction)
so rule thresholds match the 0-10 badges displayed in the UI.
"""

VALID_RULE_FIELDS = {
    "movielens",
    "imdb",
    "rt_critics",
    "rt_audience",
    "genre",
    "runtime_min",
    "busy_gap_min",
}
NUMERIC_FIELDS = {"movielens", "imdb", "rt_critics", "rt_audience", "runtime_min", "busy_gap_min"}
VALID_NUMERIC_OPS = {"gte", "gt", "lte", "lt"}
VALID_SPEEDS = {"off", "original", "light", "medium", "heavy"}


def sanitize_rules(raw_rules):
    """Validates and normalizes a list of rule dicts from Settings/API."""
    if not isinstance(raw_rules, list):
        return []
    out = []
    for idx, r in enumerate(raw_rules):
        if not isinstance(r, dict):
            continue
        field = str(r.get("field") or "").strip().lower()
        speed = str(r.get("speed") or "").strip().lower()
        if field not in VALID_RULE_FIELDS or speed not in VALID_SPEEDS:
            continue
        enabled = bool(r.get("enabled", True))
        rid = str(r.get("id") or f"rule-{idx + 1}")
        if field == "genre":
            op = "contains"
            val = str(r.get("value") or "").strip()
            if not val:
                continue
        else:
            op = str(r.get("op") or "gte").strip().lower()
            if op not in VALID_NUMERIC_OPS:
                op = "gte"
            try:
                val = float(r.get("value"))
            except (TypeError, ValueError):
                continue
        out.append({
            "id": rid,
            "enabled": enabled,
            "field": field,
            "op": op,
            "value": val,
            "speed": speed,
        })
    return out


def _movie_field_value(movie, field, probe=None):
    if field == "movielens":
        raw = movie.get("ml_prediction")
        if raw is None:
            raw = movie.get("ml_user_rating")
        return round(float(raw) * 2.0, 2) if raw is not None else None
    if field == "imdb":
        v = movie.get("imdb_rating")
        return float(v) if v is not None and float(v) > 0 else None
    if field == "rt_critics":
        v = movie.get("rt_critics")
        return float(v) if v is not None else None
    if field == "rt_audience":
        v = movie.get("rt_audience")
        return float(v) if v is not None else None
    if field == "runtime_min":
        v = movie.get("runtime_min")
        return float(v) if v is not None and float(v) > 0 else None
    if field == "busy_gap_min":
        act = (probe or {}).get("activity") or {}
        v = act.get("gap_busy_min")
        return float(v) if v is not None else None
    if field == "genre":
        return [str(g).strip().lower() for g in (movie.get("genres") or []) if g]
    return None


def _matches_rule(movie, rule, probe=None):
    field = rule["field"]
    val = _movie_field_value(movie, field, probe=probe)
    if val is None:
        return False
    if field == "genre":
        target = str(rule["value"]).strip().lower()
        return any(target == g or target in g for g in val)
    thresh = float(rule["value"])
    op = rule["op"]
    if op == "gte":
        return val >= thresh
    if op == "gt":
        return val > thresh
    if op == "lte":
        return val <= thresh
    if op == "lt":
        return val < thresh
    return False


def rule_label(rule):
    field_names = {
        "movielens": "MovieLens",
        "imdb": "IMDb",
        "rt_critics": "RT Critics",
        "rt_audience": "RT Audience",
        "genre": "Genre",
        "runtime_min": "Runtime",
        "busy_gap_min": "Busy gaps",
    }
    op_names = {"gte": "≥", "gt": ">", "lte": "≤", "lt": "<", "contains": "is"}
    fname = field_names.get(rule["field"], rule["field"])
    oname = op_names.get(rule["op"], rule["op"])
    v = rule["value"]
    if rule["field"] in ("rt_critics", "rt_audience"):
        v_str = f"{int(round(float(v)))}%"
    elif rule["field"] in ("runtime_min", "busy_gap_min"):
        v_str = f"{v:g}m"
    elif rule["field"] == "genre":
        v_str = str(v)
    else:
        v_str = f"{float(v):g}"
    return f"{fname} {oname} {v_str} → {rule['speed'].title()}"


def evaluate_movie_speed(movie, rules, default_speed, probe=None,
                         movielens_enabled=False, has_fresh_probe=False):
    """Evaluates ordered `rules` against `movie`.

    Returns `(speed, matched_rule, waiting_on)`:
      - `speed`: resolved speed (`off`/`light`/`medium`/`heavy`), or `None` if
        an earlier enabled rule needs a signal that hasn't been fetched yet.
      - `matched_rule`: the winning rule dict (or None if fell through to default).
      - `waiting_on`: None, or `'movielens'` / `'rt'` / `'analyze'` when
        evaluation should defer until that background enrichment finishes.
    """
    for rule in sanitize_rules(rules):
        if not rule["enabled"]:
            continue
        field = rule["field"]
        # If an earlier rule needs data that hasn't been fetched yet, wait rather
        # than prematurely encoding at the wrong speed.
        if field == "movielens" and movielens_enabled and float(movie.get("ml_checked_at") or 0) <= 0:
            return None, None, "movielens"
        if field in ("rt_critics", "rt_audience") and float(movie.get("rt_checked_at") or 0) <= 0:
            return None, None, "rt"
        if field == "busy_gap_min" and not has_fresh_probe and (probe is None or (probe.get("activity") or {}).get("gap_busy_min") is None):
            return None, None, "analyze"
        if _matches_rule(movie, rule, probe=probe):
            return rule["speed"], rule, None
    return default_speed, None, None
