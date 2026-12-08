"""
arr.py -- everything that talks to a Radarr/Sonarr API.

Two roles, one client class:
- the SOURCE instances (RADARR_URL/SONARR_URL): the user's real library,
  only ever read -- "does this title have a file yet, where is it, what
  quality/language is it";
- the ABRIDGED instance: the Radarr abridgerr runs itself (services.py),
  whose whole library is abridged titles. abridgerr provisions it on startup
  (see provision()) -- its own Newznab indexer, its own SABnzbd download
  client, one quality profile per speed, the root folder, an import list
  mirroring the source library (monitored) -- so it needs no manual setup.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

INDEXER_NAME = "abridgerr"
IMPORT_LIST_NAME = "abridgerr"
# The quality profile titles added from the import list start on -- see
# provision(). Only used when creating the list.
DEFAULT_LIST_PROFILE = "Heavy"
DOWNLOAD_CLIENT_NAME = "abridgerr"
CATEGORY = "abridgerr"

# Newznab categories each kind searches/advertises -- Radarr's and Sonarr's
# own defaults for a generic Newznab indexer.
NEWZNAB_CATEGORIES = {"radarr": [2000], "sonarr": [5000]}

# abridge.py's --speed modes. Each one is a quality profile on the abridged
# instances, named after it: the indexer offers one release per speed, and
# a custom format per speed (matching the ABRIDGED.<SPEED> title token)
# makes each profile accept only its own -- see provision_profiles. Listed
# lightest first, the order the profiles get created (and so listed) in.
SPEEDS = ("light", "medium", "heavy")
PROFILE_NAMES = {"light": "Light", "medium": "Medium", "heavy": "Heavy"}
# The profiles also carry the source's own custom format scores (see
# sync_profiles), so the speed format's score dwarfs any of those: a
# release of the profile's speed always clears the minimum, one of another
# speed never does. The cutoff is out of reach, so the abridged copy keeps
# following whatever file the source has.
SPEED_SCORE = 1_000_000
MIN_FORMAT_SCORE = SPEED_SCORE // 2
CUTOFF_FORMAT_SCORE = 2 * SPEED_SCORE
# How often the source's custom formats and scores are copied over again
# (they change whenever the user -- or recyclarr -- edits them).
PROFILE_SYNC_SECONDS = 15 * 60
# Radarr's/Sonarr's built-in profiles, which make no sense on an abridged
# instance -- removed at provisioning time unless something uses them.
STOCK_PROFILES = {"Any", "SD", "HD-720p", "HD-1080p", "Ultra-HD", "HD - 720p/1080p"}


def speed_title_token(speed):
    return f"ABRIDGED.{speed.upper()}"


def release_title(base, group, speed):
    """The source file's name with the speed token added before its release
    group: Radarr/Sonarr read whatever follows the last "-" as the group, so
    it stays the source's own, and custom formats keyed on it score the
    abridged release as they did the source."""
    token = speed_title_token(speed)
    if group and base.lower().endswith(f"-{group.lower()}"):
        cut = len(base) - len(group) - 1
        return f"{base[:cut]}.{token}{base[cut:]}"
    return f"{base}.{token}"


def _format_name(speed):
    return f"Abridged {PROFILE_NAMES[speed]}"

_OVERRIDE_TAG_RE = re.compile(r"^abridgerr-([a-z]+)-(.+)$", re.IGNORECASE)
_LANG_RE = re.compile(r"^[a-z]{2,3}$", re.IGNORECASE)


def log(msg):
    print(f"[arr] {msg}", flush=True)


class ArrClient:
    def __init__(self, kind, url, api_key):
        self.kind = kind  # "radarr" or "sonarr"
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.provisioned = threading.Event()  # set once provision() succeeds

    def request(self, path, method="GET", body=None, params=None, timeout=15):
        if params:
            path = f"{path}{'&' if '?' in path else '?'}{urllib.parse.urlencode(params)}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-Api-Key": self.api_key}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.url}/api/v3{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            raise RuntimeError(f"{method} {self.url}/api/v3{path} -> HTTP {e.code}: {detail}") from None
        return json.loads(raw) if raw else None

    # --- lookups -----------------------------------------------------------

    def movie_by_tmdb(self, tmdb_id):
        movies = self.request("/movie", params={"tmdbId": tmdb_id}) or []
        return movies[0] if movies else None

    def movies(self):
        return self.request("/movie") or []

    def series(self):
        return self.request("/series") or []

    def series_by_tvdb(self, tvdb_id):
        series = self.request("/series", params={"tvdbId": tvdb_id}) or []
        return series[0] if series else None

    def episode_files(self, series_id):
        return self.request("/episodefile", params={"seriesId": series_id}) or []

    def episodes(self, series_id):
        return self.request("/episode", params={"seriesId": series_id}) or []

    def tag_labels(self, entry):
        tags = {t["id"]: t["label"] for t in (self.request("/tag") or [])}
        return [tags[i] for i in entry.get("tags", []) if i in tags]


def lang_override(labels):
    """The abridgerr-lang-<code> tag on the ABRIDGED instance's entry, or
    None if it isn't set (or is set ambiguously/invalidly). Speed has no
    tag: it's the entry's quality profile (see provision_profiles)."""
    langs = []
    for label in labels:
        m = _OVERRIDE_TAG_RE.match(label)
        if m and m.group(1).lower() == "lang" and _LANG_RE.match(m.group(2)):
            langs.append(m.group(2).lower())
    return langs[0] if len(langs) == 1 else None


def original_language_alpha3(entry):
    name = (entry.get("originalLanguage") or {}).get("name")
    if not name:
        return None
    try:
        from babelfish import Language
        return Language.fromname(name).alpha3
    except Exception:
        return None


# --- provisioning ------------------------------------------------------------

def _set_fields(resource, values):
    for field in resource.get("fields", []):
        if field["name"] in values:
            field["value"] = values[field["name"]]


def _upsert(client, path, implementation, name, field_values, extra, create_only=None):
    """create_only: settings applied only when creating the resource, so
    the user can change them in the UI afterwards without a restart
    reverting them."""
    existing = next((r for r in client.request(path) if r.get("name") == name), None)
    if existing is None:
        schema = next(s for s in client.request(f"{path}/schema") if s["implementation"] == implementation)
        resource = {k: v for k, v in schema.items() if k != "presets"}
        resource["name"] = name
        resource.update(create_only or {})
    else:
        resource = existing
    _set_fields(resource, field_values)
    resource.update(extra)
    # forceSave skips the "Test" Radarr/Sonarr would otherwise run first --
    # an empty RSS feed (nothing requested yet) fails the indexer test.
    if existing is None:
        client.request(path, method="POST", body=resource, params={"forceSave": "true"})
        log(f"{client.kind} @ {client.url}: created {path.strip('/')} {name!r}")
    else:
        client.request(f"{path}/{existing['id']}", method="PUT", body=resource, params={"forceSave": "true"})


def _format_key(fmt):
    """What a custom format matches on -- for telling whether the copy
    differs from the source's, ignoring ids and UI metadata."""
    return (fmt.get("includeCustomFormatWhenRenaming", False),
            sorted((spec["implementation"], spec["name"], spec.get("negate", False), spec.get("required", False),
                    json.dumps({f["name"]: f.get("value") for f in spec.get("fields", [])}, sort_keys=True))
                   for spec in fmt.get("specifications", [])))


def _sync_formats(client, source):
    """The speed formats, plus a copy of every custom format the source
    has. Copies of formats since removed from the source are deleted.
    Returns name -> id of what the abridged instance has now."""
    own = {_format_name(speed): speed for speed in SPEEDS}
    wanted = {f["name"]: {"name": f["name"],
                          "includeCustomFormatWhenRenaming": f.get("includeCustomFormatWhenRenaming", False),
                          "specifications": [{k: v for k, v in spec.items() if k != "id"}
                                             for spec in f.get("specifications", [])]}
              for f in source.request("/customformat") or [] if f["name"] not in own}
    for name, speed in own.items():
        wanted[name] = {"name": name, "includeCustomFormatWhenRenaming": False, "specifications": [{
            "name": "Release title",
            "implementation": "ReleaseTitleSpecification",
            "negate": False,
            "required": True,
            # Also matches the "-ABRIDGED-HEAVY" form older releases were
            # named with, so files already imported keep their speed.
            "fields": [{"name": "value", "value": rf"\bABRIDGED[.-]{speed.upper()}\b"}],
        }]}

    existing = {f["name"]: f for f in client.request("/customformat") or []}
    changed = 0
    for name, body in wanted.items():
        current = existing.get(name)
        if current is None:
            existing[name] = client.request("/customformat", method="POST", body=body)
            changed += 1
        elif _format_key(current) != _format_key(body):
            existing[name] = client.request(f"/customformat/{current['id']}", method="PUT",
                                            body={**body, "id": current["id"]})
            changed += 1
    for name in [n for n in existing if n not in wanted]:
        client.request(f"/customformat/{existing.pop(name)['id']}", method="DELETE")
        changed += 1
    if changed:
        log(f"{client.kind} @ {client.url}: synced custom formats from the source ({changed} added/changed/removed)")
    return {name: f["id"] for name, f in existing.items()}


def _source_scores(source):
    """Custom format name -> score in the source's quality profiles that
    any title uses -- the highest, where several of them score it."""
    titles = source.movies() if source.kind == "radarr" else source.series()
    used = {t.get("qualityProfileId") for t in titles}
    scores = {}
    for profile in source.request("/qualityprofile") or []:
        if profile["id"] in used:
            for item in profile.get("formatItems", []):
                scores[item["name"]] = max(scores.get(item["name"], item["score"]), item["score"])
    return scores


def _allow_all(items):
    for item in items:
        item["allowed"] = True
        _allow_all(item.get("items", []))


def _item_id(item):
    return item["id"] if item.get("items") else item["quality"]["id"]


def provision_profiles(client, source):
    """One quality profile per speed. Every quality is allowed (an abridged
    file is only ever as good as its source, whatever that is) with the
    highest as the cutoff, so a better source upgrades the abridged copy
    too. Custom formats are the source's own, scored as in the source's
    profiles, so a source upgrade on custom formats alone (a better release
    group, say) upgrades the abridged copy as well. Speed is enforced on
    top: each profile gives its own speed's format a score no source score
    comes near and requires it -- so it accepts only that speed's release,
    and switching a title to another profile makes the other speed an
    upgrade, re-abridging it. Rerun every PROFILE_SYNC_SECONDS, so changes
    to the source's formats and scores follow; only what differs is
    written."""
    format_ids = _sync_formats(client, source)
    scores = _source_scores(source)
    own = {_format_name(speed) for speed in SPEEDS}

    profiles = {p["name"]: p for p in client.request("/qualityprofile") or []}
    for speed in SPEEDS:
        name = PROFILE_NAMES[speed]
        profile = profiles.get(name)
        if profile is None:
            profile = client.request("/qualityprofile/schema")
            profile["name"] = name
            _allow_all(profile["items"])
            profile["cutoff"] = _item_id(profile["items"][-1])
            profile["upgradeAllowed"] = True
            if "language" in profile:  # Radarr only
                profile["language"] = {"id": -1, "name": "Any"}
        before = json.dumps(profile, sort_keys=True)
        profile["formatItems"] = [{
            "format": format_id, "name": format_name,
            "score": (SPEED_SCORE if format_name == _format_name(speed) else 0) if format_name in own
                     else scores.get(format_name, 0),
        } for format_name, format_id in format_ids.items()]
        profile["minFormatScore"] = MIN_FORMAT_SCORE
        profile["cutoffFormatScore"] = CUTOFF_FORMAT_SCORE
        if "id" not in profile:
            client.request("/qualityprofile", method="POST", body=profile)
            log(f"{client.kind} @ {client.url}: created quality profile {name!r}")
        elif json.dumps(profile, sort_keys=True) != before:
            client.request(f"/qualityprofile/{profile['id']}", method="PUT", body=profile)

    for name, profile in profiles.items():
        if name in STOCK_PROFILES:
            try:
                client.request(f"/qualityprofile/{profile['id']}", method="DELETE")
                log(f"{client.kind} @ {client.url}: removed stock quality profile {name!r}")
            except RuntimeError:
                pass  # still in use by something -- leave it


def provision(client, source, abridgerr_url, api_key, root_folder):
    """Idempotently points an ABRIDGED instance at abridgerr: the Newznab
    indexer, the SABnzbd download client, the per-speed quality profiles,
    its root folder, and the import list mirroring the source library. Safe to run
    on every startup -- existing entries (matched by name/path) are updated
    in place rather than duplicated."""
    kind = client.kind
    parsed = urllib.parse.urlparse(abridgerr_url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    _upsert(client, "/indexer", "Newznab", INDEXER_NAME,
            {"baseUrl": f"{abridgerr_url.rstrip('/')}/newznab/{kind}",
             "apiPath": "/api",
             "apiKey": api_key,
             "categories": NEWZNAB_CATEGORIES[kind],
             "animeCategories": []},
            {"enableRss": True, "enableAutomaticSearch": True, "enableInteractiveSearch": True,
             "priority": 25})

    category_field = "movieCategory" if kind == "radarr" else "tvCategory"
    _upsert(client, "/downloadclient", "Sabnzbd", DOWNLOAD_CLIENT_NAME,
            {"host": parsed.hostname,
             "port": port,
             "useSsl": parsed.scheme == "https",
             "urlBase": f"/sab/{kind}",
             "apiKey": api_key,
             category_field: CATEGORY},
            {"enable": True, "protocol": "usenet", "priority": 1,
             "removeCompletedDownloads": True, "removeFailedDownloads": True})

    provision_profiles(client, source)

    roots = client.request("/rootfolder") or []
    if not any(r["path"].rstrip("/") == str(root_folder).rstrip("/") for r in roots):
        client.request("/rootfolder", method="POST", body={"path": str(root_folder)})
        log(f"{kind} @ {client.url}: added root folder {root_folder}")

    # Mirrors every source-library title that has a file into this
    # instance, monitored and searched on add: everything gets abridged as
    # soon as it's downloaded, and deleting a title here (with the app's "Add
    # List Exclusion" ticked) is how to opt out. A "Radarr"/"Sonarr" list type
    # pointed at abridgerr's mock API (see server.py), because the apps sync
    # those types natively and often (Radarr every 15 minutes, Sonarr every 5).
    # Needs the profiles and root folder above to exist first.
    profile_id = next(p["id"] for p in client.request("/qualityprofile") if p["name"] == DEFAULT_LIST_PROFILE)
    list_url = f"{abridgerr_url.rstrip('/')}/list/{kind}"
    if kind == "sonarr":
        _upsert(client, "/importlist", "SonarrImport", IMPORT_LIST_NAME,
                {"baseUrl": list_url, "apiKey": api_key, "syncSeasonMonitoring": False,
                 "profileIds": [], "tagIds": [], "rootFolderPaths": [], "languageProfileIds": []},
                {"enableAutomaticAdd": True},
                create_only={"shouldMonitor": "all", "monitorNewItems": "all", "searchForMissingEpisodes": True,
                             "qualityProfileId": profile_id, "rootFolderPath": str(root_folder),
                             "seriesType": "standard", "seasonFolder": True})
    if kind == "radarr":
        _upsert(client, "/importlist", "RadarrImport", IMPORT_LIST_NAME,
                {"baseUrl": list_url, "apiKey": api_key,
                 "profileIds": [], "tagIds": [], "rootFolderPaths": []},
                {"enabled": True, "enableAuto": True},
                create_only={"monitor": "movieOnly", "searchOnAdd": True, "qualityProfileId": profile_id,
                             "rootFolderPath": str(root_folder),
                             # Every listed movie already has a source file,
                             # so it's available by definition -- a stricter
                             # setting would only stop Radarr searching for
                             # it (e.g. a WEB release before its "released"
                             # date).
                             "minimumAvailability": "announced"})


def provision_forever(client, source, abridgerr_url, api_key, root_folder, retry_seconds=30):
    """Runs provision() until it succeeds once -- the abridged instance may
    well start after abridgerr does -- then keeps the quality profiles in
    sync with the source's every PROFILE_SYNC_SECONDS."""
    def loop():
        while True:
            try:
                provision(client, source, abridgerr_url, api_key, root_folder)
                client.provisioned.set()
                log(f"{client.kind} @ {client.url}: provisioned (indexer, download client, quality profiles, root folder, import list)")
                break
            except Exception as e:
                log(f"[!] Couldn't provision {client.kind} @ {client.url} yet ({e}) -- "
                    f"retrying in {retry_seconds}s.")
                time.sleep(retry_seconds)
        while True:
            time.sleep(PROFILE_SYNC_SECONDS)
            try:
                provision_profiles(client, source)
            except Exception as e:
                log(f"[!] {client.kind} @ {client.url}: syncing quality profiles from the source failed ({e}).")
    threading.Thread(target=loop, daemon=True).start()
