"""
plex.py -- Targeted Plex library refresh and watch-cursor (viewOffset) remapping
scoped strictly to Abridgerr's abridged library sections (never touching the
user's separate original-speed libraries).
"""
from pathlib import Path, PurePosixPath
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


def log(msg):
    print(f"[plex] {msg}", flush=True)


_SPEED_EDITION_LABELS = {
    "light": "Abridged Light",
    "medium": "Abridged Medium",
    "heavy": "Abridged Heavy",
}


def edition_label_for_speed(speed):
    """Returns Plex's native Edition label for an abridged speed, or '' to clear for Original."""
    return _SPEED_EDITION_LABELS.get((speed or "").strip().lower(), "")


def _fmt_mmss(ms):
    sec = max(0, int(round(ms / 1000.0)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _norm_path(p):
    return str(p or "").replace("\\", "/").rstrip("/")


class PlexClient:
    def __init__(self, url, token):
        self.url = (url or "").strip().rstrip("/")
        self.token = (token or "").strip()

    @property
    def configured(self):
        return bool(self.url and self.token)

    def _headers(self):
        return {
            "X-Plex-Token": self.token,
            "X-Plex-Client-Identifier": "abridgerr",
            "X-Plex-Product": "Abridgerr",
            "X-Plex-Version": "1.0",
        }

    def _get_xml(self, path, timeout=10):
        req = urllib.request.Request(f"{self.url}{path}", headers=self._headers())
        raw = urllib.request.urlopen(req, timeout=timeout).read()
        return ET.fromstring(raw)

    def _get_ok(self, path, timeout=10):
        req = urllib.request.Request(f"{self.url}{path}", headers=self._headers())
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
            return resp.status

    def _put_ok(self, path, timeout=10):
        req = urllib.request.Request(f"{self.url}{path}", headers=self._headers(), method="PUT")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
            return resp.status

    def set_movie_edition(self, section_id, rating_key, speed):
        """Sets Plex's native Edition tag (requires Plex Pass) to the active
        abridged speed, or clears it when switched to Original (1x)."""
        label = edition_label_for_speed(speed)
        qs = urllib.parse.urlencode({
            "type": "1",
            "id": str(rating_key),
            "editionTitle.value": label,
            "editionTitle.locked": "1" if label else "0",
        })
        self._put_ok(f"/library/sections/{section_id}/all?{qs}", timeout=10)
        return label

    def find_abridged_section(self, media_type, root_folder):
        """Returns (section_id, plex_root_path) for the Plex section whose
        Location matches our abridged root_folder basename (e.g. 'abridged-movies').
        Never falls back to non-abridged libraries."""
        if not self.configured or not root_folder:
            return None, None
        want_type = "movie" if media_type == "movie" else "show"
        root_name = Path(root_folder).name.lower()
        if not root_name:
            return None, None
        root = self._get_xml("/library/sections")
        for d in root.findall("Directory"):
            if (d.attrib.get("type") or "").lower() != want_type:
                continue
            sec_id = d.attrib.get("key")
            for loc in d.findall("Location"):
                loc_path = _norm_path(loc.attrib.get("path"))
                if PurePosixPath(loc_path).name.lower() == root_name:
                    return sec_id, loc_path
        return None, None

    def to_plex_path(self, local_path, local_root, plex_root):
        """Translates Abridgerr's container path (e.g. /mnt/media/abridged-movies/Foo/Bar.mp4)
        into Plex's container path (e.g. /mnt/abridged-movies/Foo/Bar.mp4)."""
        if not local_path or not local_root or not plex_root:
            return None
        try:
            rel = Path(local_path).resolve().relative_to(Path(local_root).resolve())
            return f"{_norm_path(plex_root)}/{rel.as_posix()}"
        except Exception:
            return None

    def find_movie_in_section(self, section_id, tmdb_id=None, filename=None, folder_name=None):
        """Finds a movie Video element strictly inside `section_id`."""
        xml = self._get_xml(f"/library/sections/{section_id}/all?includeGuids=1")
        tmdb_guid = f"tmdb://{int(tmdb_id)}" if tmdb_id else None
        by_guid = None
        for v in xml.findall("Video"):
            parts = [_norm_path(p.attrib.get("file")) for p in v.findall(".//Part") if p.attrib.get("file")]
            guids = [g.attrib.get("id") for g in v.findall("Guid") if g.attrib.get("id")]
            info = {
                "rating_key": v.attrib.get("ratingKey"),
                "title": v.attrib.get("title") or "",
                "view_offset_ms": int(v.attrib["viewOffset"]) if v.attrib.get("viewOffset") else None,
                "duration_ms": int(v.attrib["duration"]) if v.attrib.get("duration") else None,
                "files": parts,
            }
            if filename and any(PurePosixPath(f).name == filename for f in parts):
                return info
            if folder_name and any(PurePosixPath(f).parent.name == folder_name for f in parts):
                by_guid = by_guid or info
            if tmdb_guid and tmdb_guid in guids:
                by_guid = info
        return by_guid

    def find_episode_in_section(self, section_id, tvdb_id=None, show_folder=None,
                                filename=None, season=None, episode=None):
        """Finds an episode Video element strictly inside `section_id`."""
        shows = self._get_xml(f"/library/sections/{section_id}/all?includeGuids=1")
        tvdb_guid = f"tvdb://{int(tvdb_id)}" if tvdb_id else None
        show_rk = None
        for d in shows.findall("Directory"):
            guids = [g.attrib.get("id") for g in d.findall("Guid") if g.attrib.get("id")]
            locs = [_norm_path(l.attrib.get("path")) for l in d.findall("Location") if l.attrib.get("path")]
            if tvdb_guid and tvdb_guid in guids:
                show_rk = d.attrib.get("ratingKey")
                break
            if show_folder and any(PurePosixPath(l).name == show_folder for l in locs):
                show_rk = d.attrib.get("ratingKey")
        if not show_rk:
            return None
        leaves = self._get_xml(f"/library/metadata/{show_rk}/allLeaves")
        fallback = None
        for v in leaves.findall("Video"):
            parts = [_norm_path(p.attrib.get("file")) for p in v.findall(".//Part") if p.attrib.get("file")]
            info = {
                "rating_key": v.attrib.get("ratingKey"),
                "title": v.attrib.get("title") or "",
                "view_offset_ms": int(v.attrib["viewOffset"]) if v.attrib.get("viewOffset") else None,
                "duration_ms": int(v.attrib["duration"]) if v.attrib.get("duration") else None,
                "files": parts,
            }
            if filename and any(PurePosixPath(f).name == filename for f in parts):
                return info
            try:
                p_idx = int(v.attrib.get("parentIndex", -1))
                e_idx = int(v.attrib.get("index", -1))
                if season is not None and episode is not None and p_idx == int(season) and e_idx == int(episode):
                    fallback = info
            except (TypeError, ValueError):
                pass
        return fallback

    def refresh_section(self, section_id, plex_dir=None):
        if plex_dir:
            qs = urllib.parse.urlencode({"path": plex_dir})
            self._get_ok(f"/library/sections/{section_id}/refresh?{qs}", timeout=10)
        else:
            self._get_ok(f"/library/sections/{section_id}/refresh", timeout=10)

    def set_progress(self, rating_key, offset_ms):
        qs = urllib.parse.urlencode({
            "key": str(rating_key),
            "identifier": "com.plexapp.plugins.library",
            "time": str(max(0, int(round(offset_ms)))),
            "state": "stopped",
        })
        self._get_ok(f"/:/progress?{qs}", timeout=10)


def read_abridged_watch_cursor(settings, media_type, root_folder, output_path,
                               tmdb_id=None, tvdb_id=None, show_folder=None,
                               season=None, episode=None):
    """Reads the current in-progress Plex watch cursor (in ms) strictly from the
    abridged library section. Returns dict with section_id/plex_root/view_offset_ms/duration_ms,
    or None if Plex isn't configured or the item isn't mid-watch."""
    client = PlexClient(settings.get("plex_url"), settings.get("plex_token"))
    if not client.configured:
        return None
    try:
        sec_id, plex_root = client.find_abridged_section(media_type, root_folder)
        if not sec_id:
            return None
        fname = Path(output_path).name if output_path else None
        folder = Path(output_path).parent.name if output_path else None
        if media_type == "movie":
            item = client.find_movie_in_section(sec_id, tmdb_id=tmdb_id, filename=fname, folder_name=folder)
        else:
            item = client.find_episode_in_section(
                sec_id, tvdb_id=tvdb_id, show_folder=show_folder,
                filename=fname, season=season, episode=episode,
            )
        if not item:
            return None
        offset = item.get("view_offset_ms")
        dur = item.get("duration_ms") or 0
        # Only remap active mid-watch cursors (>= 5s in, and > 15s before end)
        if offset is None or offset < 5000 or (dur > 0 and offset >= dur - 15000):
            return None
        return {
            "section_id": sec_id,
            "plex_root": plex_root,
            "rating_key": item["rating_key"],
            "title": item["title"],
            "view_offset_ms": offset,
            "duration_ms": dur,
        }
    except Exception as e:
        log(f"Watch cursor lookup skipped/failed: {e}")
        return None


def refresh_and_apply_plex_cursor(settings, media_type, root_folder, target_path,
                                  old_cursor=None, new_offset_ms=None,
                                  old_speed=None, new_speed=None,
                                  tmdb_id=None, tvdb_id=None, show_folder=None,
                                  season=None, episode=None, title=""):
    """Refreshes ONLY the abridged Plex library section (and folder), then —
    if an in-progress watch cursor was remapped — waits briefly for Plex to
    index the new file and applies the remapped viewOffset."""
    client = PlexClient(settings.get("plex_url"), settings.get("plex_token"))
    if not client.configured:
        return False
    try:
        sec_id = (old_cursor or {}).get("section_id")
        plex_root = (old_cursor or {}).get("plex_root")
        if not sec_id:
            sec_id, plex_root = client.find_abridged_section(media_type, root_folder)
        if not sec_id:
            log(f"No matching Plex abridged section found for {root_folder}")
            return False

        plex_target = client.to_plex_path(target_path, root_folder, plex_root)
        plex_dir = str(PurePosixPath(plex_target).parent) if plex_target else None
        client.refresh_section(sec_id, plex_dir=plex_dir)

        need_cursor = old_cursor is not None and new_offset_ms is not None
        need_edition = media_type == "movie" and bool(new_speed)
        if not need_cursor and not need_edition:
            return True

        new_fname = Path(target_path).name
        folder = Path(target_path).parent.name
        matched = None
        # Wait up to ~20s for Plex to index the newly placed file
        for _ in range(14):
            time.sleep(1.5)
            if media_type == "movie":
                cand = client.find_movie_in_section(sec_id, tmdb_id=tmdb_id, filename=new_fname, folder_name=folder)
            else:
                cand = client.find_episode_in_section(
                    sec_id, tvdb_id=tvdb_id, show_folder=show_folder,
                    filename=new_fname, season=season, episode=episode,
                )
            if cand:
                matched = cand
                if any(PurePosixPath(f).name == new_fname for f in cand.get("files") or []):
                    break

        rk = (matched or old_cursor or {}).get("rating_key")
        if not rk:
            return False

        label = title or (matched or old_cursor or {}).get("title") or f"rk={rk}"
        if need_edition:
            try:
                ed = client.set_movie_edition(sec_id, rk, new_speed)
                log(f"Set Plex Edition for {label}: {ed or '(cleared for Original)'}")
            except Exception as e:
                log(f"Plex Edition update skipped/failed for {label}: {e}")

        if need_cursor:
            new_dur = (matched or {}).get("duration_ms") or 0
            clamped_ms = int(round(new_offset_ms))
            if new_dur > 10000:
                clamped_ms = min(clamped_ms, new_dur - 5000)
            clamped_ms = max(1000, clamped_ms)
            client.set_progress(rk, clamped_ms)
            log(
                f"Remapped watch cursor for {label} ({old_speed} -> {new_speed}): "
                f"{_fmt_mmss(old_cursor['view_offset_ms'])} -> {_fmt_mmss(clamped_ms)}"
            )
        return True
    except Exception as e:
        log(f"Plex refresh/cursor remap failed: {e}")
        return False
