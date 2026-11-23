"""Real intro / recap / credits times for an episode, from community databases (no keys needed):

- anime:  AniSkip   (api.aniskip.com)  by MyAnimeList id + episode  -> opening, ending, recap
- TV/movies: IntroDB (api.introdb.app) by IMDb id + season/episode   -> intro, recap, outro
Result: [{"type": "intro"|"recap"|"credits", "start": sec, "end": sec}] sorted by start; [] if unknown.
Cached in memory per episode. No Qt; blocking, call from a worker thread.
"""

import json
import urllib.parse
import urllib.request

UA = "VideoCapture/1.3 (intro skip)"
_cache: dict[tuple, list] = {}


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def anime(mal_id: int, episode: int, length: float = 0) -> list[dict]:
    key = ("mal", mal_id, episode)
    if key not in _cache:
        q = urllib.parse.urlencode([("types", t) for t in ("op", "ed", "recap", "mixed-op", "mixed-ed")]
                                   + [("episodeLength", int(length or 0))])
        try:
            d = _get_json(f"https://api.aniskip.com/v2/skip-times/{mal_id}/{episode}?{q}")
        except OSError:
            return []  # not cached: try again next time
        names = {"op": "intro", "mixed-op": "intro", "ed": "credits", "mixed-ed": "credits", "recap": "recap"}
        segs = []
        for r in d.get("results") or []:
            iv = r.get("interval") or {}
            kind = names.get(r.get("skipType"))
            if kind and iv.get("endTime", 0) > iv.get("startTime", 0):
                segs.append({"type": kind, "start": float(iv["startTime"]), "end": float(iv["endTime"]),
                             "length": float(r.get("episodeLength") or 0)})
        _cache[key] = _scale(segs, length)
    return _cache[key]


def tv(imdb: str, season: int | None, episode: int | None) -> list[dict]:
    key = ("imdb", imdb, season, episode)
    if key not in _cache:
        params = {"imdb_id": imdb}
        if season and episode:
            params.update(season=season, episode=episode)
        try:
            d = _get_json("https://api.introdb.app/segments?" + urllib.parse.urlencode(params))
        except OSError:
            return []
        segs = []
        for src, kind in (("intro", "intro"), ("recap", "recap"), ("outro", "credits")):
            s = d.get(src)
            if s and s.get("end_sec", 0) > s.get("start_sec", 0):
                segs.append({"type": kind, "start": float(s["start_sec"]), "end": float(s["end_sec"])})
        _cache[key] = sorted(segs, key=lambda x: x["start"])
    return _cache[key]


def _scale(segs: list[dict], length: float) -> list[dict]:
    """AniSkip times belong to the release they were submitted for; if our file is a bit longer or shorter
    (different source / extra logo), shift by the length difference only when it is small."""
    out = []
    for s in segs:
        diff = (length - s["length"]) if length and s.get("length") else 0
        shift = diff if 0 < abs(diff) <= 5 else 0
        out.append({"type": s["type"], "start": max(0.0, s["start"] + shift), "end": s["end"] + shift})
    return sorted(out, key=lambda x: x["start"])


def at(segments: list[dict], t: float) -> dict | None:
    """The segment playing at time t (seconds), if any."""
    return next((s for s in segments if s["start"] - 0.5 <= t < s["end"] - 1), None)
