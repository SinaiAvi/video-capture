"""Online subtitle search for the built-in player.

- Wizdom (wizdom.xyz): Hebrew subtitles, public API, no key. Searched by IMDb id + season/episode.
- The IMDb id comes from IMDb's public search-box suggestions (no key), or from Trakt once connected.
- OpenSubtitles (api.opensubtitles.com): many languages; needs the user's own API key (Settings).
Downloaded subtitles are saved next to the video as "<video name>.<lang>.srt", so the player
loads them automatically next time.
No Qt here; blocking calls, run from a worker thread.
"""

import io
import json
import re
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

UA = "VideoCapture/1.3 (subtitle search)"
SUB_EXT = (".srt", ".vtt", ".ass", ".ssa", ".sub")


def _get(url: str, headers: dict | None = None, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ----------------------------------------------------------------------------- IMDb id from a name
def imdb_search(name: str, trakt_client_id: str = "") -> list[dict]:
    """[{imdb, title, year, kind}] - kind: 'series' | 'movie'. Trakt's official search when a Trakt key is
    set, otherwise IMDb's public search-box suggestions."""
    if trakt_client_id:
        try:
            import trakt
            found = [{"imdb": r["ids"]["imdb"], "title": r["title"], "year": r.get("year"),
                      "kind": "series" if r["kind"] == "show" else "movie"}
                     for r in trakt.Trakt(trakt_client_id).search(name) if (r.get("ids") or {}).get("imdb")]
            if found:
                return found
        except Exception:  # fall back to IMDb suggestions
            pass
    q = re.sub(r"[^\w\s]", " ", name, flags=re.UNICODE).strip().lower()
    if not q:
        return []
    data, last = None, None
    for attempt in range(3):  # IMDb's suggestion servers sometimes reset connections: retry, both hosts
        for host in ("v3.sg.media-imdb.com", "v2.sg.media-imdb.com"):
            try:
                data = json.loads(_get(f"https://{host}/suggestion/x/{urllib.parse.quote(q)}.json", timeout=10))
                break
            except OSError as e:
                last = e
        if data is not None:
            break
    if data is None:
        raise OSError(f"IMDb lookup failed: {last}")
    out = []
    for x in data.get("d", []):
        if not str(x.get("id", "")).startswith("tt"):
            continue
        qid = (x.get("qid") or "").lower()
        kind = "series" if "series" in qid else ("movie" if qid in ("movie", "tvmovie", "video") else None)
        if kind:
            out.append({"imdb": x["id"], "title": x.get("l") or x["id"], "year": x.get("y"), "kind": kind})
    return out


# ----------------------------------------------------------------------------- Wizdom (Hebrew)
def wizdom_search(imdb: str, season: int | None = None, episode: int | None = None) -> list[dict]:
    """[{source, id, name, lang}] for a movie (no season) or an episode."""
    params = {"action": "by_id", "imdb": imdb, "version": "1"}
    if season and episode:
        params.update(season=season, episode=episode)
    data = json.loads(_get("https://wizdom.xyz/api/search?" + urllib.parse.urlencode(params)))
    if not isinstance(data, list):
        return []
    return [{"source": "Wizdom", "id": str(x["id"]), "name": x.get("versioname") or str(x["id"]), "lang": "he"}
            for x in data if x.get("id")]


def wizdom_download(sub_id: str) -> tuple[str, bytes]:
    """(file name, subtitle bytes); Wizdom serves a zip with one subtitle file."""
    return _unpack(_get(f"https://wizdom.xyz/api/files/sub/{urllib.parse.quote(sub_id)}"), f"wizdom-{sub_id}.srt")


# ----------------------------------------------------------------------------- OpenSubtitles (needs key)
OS_API = "https://api.opensubtitles.com/api/v1"


def opensubtitles_search(api_key: str, imdb: str, season: int | None, episode: int | None,
                         langs: str = "he,en") -> list[dict]:
    num = re.sub(r"\D", "", imdb).lstrip("0")
    params = {"languages": langs}
    if season and episode:
        params.update(parent_imdb_id=num, season_number=season, episode_number=episode)
    else:
        params["imdb_id"] = num
    data = json.loads(_get(f"{OS_API}/subtitles?" + urllib.parse.urlencode(params),
                           {"Api-Key": api_key, "Accept": "application/json"}))
    out = []
    for x in data.get("data", []):
        a = x.get("attributes") or {}
        files = a.get("files") or []
        if files:
            out.append({"source": "OpenSubtitles", "id": str(files[0]["file_id"]), "lang": a.get("language") or "",
                        "name": a.get("release") or files[0].get("file_name") or str(files[0]["file_id"])})
    return out


def opensubtitles_download(api_key: str, file_id: str) -> tuple[str, bytes]:
    body = json.dumps({"file_id": int(file_id)}).encode()
    req = urllib.request.Request(f"{OS_API}/download", data=body, method="POST",
                                 headers={"User-Agent": UA, "Api-Key": api_key, "Content-Type": "application/json",
                                          "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        link = json.loads(r.read())
    return _unpack(_get(link["link"]), link.get("file_name") or f"os-{file_id}.srt")


# ----------------------------------------------------------------------------- files
def _unpack(data: bytes, fallback_name: str) -> tuple[str, bytes]:
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(SUB_EXT)]
            if not names:
                raise ValueError("the download contained no subtitle file")
            return Path(names[0]).name, z.read(names[0])
    return fallback_name, data


def save_next_to(video: Path, name: str, data: bytes, lang: str) -> Path:
    """Save as '<video stem>.<lang>[.n].<ext>' so the player loads it automatically next time."""
    ext = Path(name).suffix.lower() if Path(name).suffix.lower() in SUB_EXT else ".srt"
    target = video.with_name(f"{video.stem}.{lang or 'sub'}{ext}")
    n = 2
    while target.exists() and target.read_bytes() != data:
        target = video.with_name(f"{video.stem}.{lang or 'sub'}.{n}{ext}")
        n += 1
    target.write_bytes(data)
    return target


def rank(results: list[dict], video_name: str) -> list[dict]:
    """Best match first: most shared words with the video's file name (release group, quality)."""
    words = set(re.findall(r"[a-z0-9]+", video_name.lower()))
    return sorted(results, key=lambda r: -len(words & set(re.findall(r"[a-z0-9]+", r["name"].lower()))))
