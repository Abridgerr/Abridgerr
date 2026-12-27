"""
arr.py -- Minimal read-only client for the user's source Radarr and Sonarr
instances, plus language normalization and release title helpers.
"""
import http.client
import json
import re
import ssl
import threading
import urllib.parse

from abridge_core.subtitles import canonical_lang

SPEEDS = ("light", "medium", "heavy")

_ARR_LANG_NAME_TO_ALPHA3 = {
    "albanian": "sqi", "arabic": "ara", "bosnian": "bos", "cantonese": "zho",
    "chinese": "zho", "croatian": "hrv", "czech": "ces", "dutch": "nld",
    "english": "eng", "estonian": "est", "farsi": "fas", "filipino": "fil",
    "finnish": "fin", "flemish": "nld", "french": "fra", "german": "deu",
    "greek": "ell", "hebrew": "heb", "hindi": "hin", "hungarian": "hun",
    "icelandic": "isl", "indonesian": "ind", "italian": "ita", "japanese": "jpn",
    "korean": "kor", "kurdish": "kur", "latvian": "lav", "lithuanian": "lit",
    "malay": "msa", "mandarin": "zho", "mongolian": "mon", "nepali": "nep",
    "norwegian": "nor", "odia": "ori", "oriya": "ori", "pashto": "pus",
    "persian": "fas", "polish": "pol", "portuguese": "por", "punjabi": "pan",
    "romanian": "ron", "russian": "rus", "serbian": "srp", "slovak": "slk",
    "slovenian": "slv", "spanish": "spa", "swahili": "swa", "swedish": "swe",
    "tagalog": "tgl", "thai": "tha", "turkish": "tur", "ukrainian": "ukr",
    "vietnamese": "vie",
}


def codec_title_token(video_codec="hevc"):
    return "H264" if (video_codec or "").lower() == "h264" else "HEVC"


def speed_title_token(speed):
    return f"ABRIDGED.{speed.upper()}"


def release_title(base, speed, video_codec="hevc"):
    """Appends .ABRIDGED.<SPEED>.<CODEC> to the original filename stem."""
    return f"{base}.{speed_title_token(speed)}.{codec_title_token(video_codec)}"


def original_language_alpha3(entry):
    name = (entry.get("originalLanguage") or {}).get("name")
    if not name:
        return None
    cleaned = name.strip()
    base = re.sub(r"\s*\([^)]*\)\s*$", "", cleaned).strip()
    for candidate in (cleaned.lower(), base.lower()):
        if candidate in _ARR_LANG_NAME_TO_ALPHA3:
            return _ARR_LANG_NAME_TO_ALPHA3[candidate]
    for candidate in (cleaned, base):
        try:
            from babelfish import Language
            return canonical_lang(Language.fromname(candidate).alpha3)
        except Exception:
            pass
    return None


class ArrClient:
    """Thread-safe HTTP keep-alive client for reading source Radarr/Sonarr."""

    def __init__(self, kind, url, api_key):
        self.kind = kind
        self.url = url.rstrip("/")
        self.api_key = api_key
        parsed = urllib.parse.urlparse(self.url)
        self._scheme = parsed.scheme or "http"
        self._host = parsed.hostname
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self._local = threading.local()

    def _get_conn(self, timeout):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.timeout = timeout
            return conn
        if self._scheme == "https":
            conn = http.client.HTTPSConnection(
                self._host, self._port, timeout=timeout, context=ssl.create_default_context()
            )
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=timeout)
        self._local.conn = conn
        return conn

    def _reset_conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    def _raw_request(self, full_path, method="GET", body=None, headers=None, timeout=15):
        hdrs = {"X-Api-Key": self.api_key, "Connection": "keep-alive", **(headers or {})}
        last_err = None
        for attempt in range(2):
            conn = self._get_conn(timeout)
            try:
                conn.request(method, full_path, body=body, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read()
                return resp.status, resp.getheader("Content-Type", "application/octet-stream"), raw
            except (http.client.HTTPException, ConnectionError, BrokenPipeError, OSError) as e:
                self._reset_conn()
                last_err = e
                if attempt == 0:
                    continue
                raise RuntimeError(f"{method} {self.url}{full_path} failed: {e}") from None
        raise RuntimeError(f"{method} {self.url}{full_path} failed: {last_err}")

    def request(self, path, method="GET", body=None, params=None, timeout=15):
        if params:
            path = f"{path}{'&' if '?' in path else '?'}{urllib.parse.urlencode(params)}"
        full_path = f"{self._base_path}/api/v3{path}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        status, _, raw = self._raw_request(full_path, method=method, body=data, headers=headers, timeout=timeout)
        if status >= 400:
            detail = raw.decode(errors="replace")[:500]
            raise RuntimeError(f"{method} {self.url}/api/v3{path} -> HTTP {status}: {detail}")
        return json.loads(raw) if raw else None

    def fetch_binary(self, relative_or_abs_path, timeout=10):
        """Fetches artwork (/MediaCover/...) from the source instance."""
        path = relative_or_abs_path
        if not path.startswith("/"):
            path = "/" + path
        if self._base_path and not path.startswith(self._base_path + "/"):
            path = f"{self._base_path}{path}"
        return self._raw_request(path, method="GET", timeout=timeout)

    def movies(self):
        return self.request("/movie") or []

    def delete_movie(self, movie_id, delete_files=True, add_import_exclusion=True):
        return self.request(
            f"/movie/{int(movie_id)}",
            method="DELETE",
            params={
                "deleteFiles": "true" if delete_files else "false",
                "addImportExclusion": "true" if add_import_exclusion else "false",
            },
            timeout=30,
        )

    def series(self):
        return self.request("/series") or []

    def episode_files(self, series_id):
        return self.request("/episodefile", params={"seriesId": series_id}) or []

    def episodes(self, series_id):
        return self.request("/episode", params={"seriesId": series_id}) or []

    def system_status(self):
        return self.request("/system/status", timeout=5)
