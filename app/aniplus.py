"""Reads aniplus.co's public pages (the same pages the browser shows) to get exact episode links.

aniplus is a Next.js site: every page carries its data in `self.__next_f.push([1, "..."])` blocks.
- an episode page  /episode/<id>  names its show (anime_id), its episode number and the show's
  AniList id (anilistId) - so a watched episode is identified exactly, no title guessing;
- a show page  /anime/<id>  lists every episode (episode_id + episodeNumber) and the other
  seasons of the series (animeId + seasonNumber).
Episode ids are NOT in order (episode 2 can have a higher or lower id than episode 3), so links
are always looked up, never calculated.
No Qt here; blocking calls, run on the library's worker thread.
"""

import json
import re
import urllib.request

BASE = "https://aniplus.co"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0 Safari/537.36"
EPISODE_URL = re.compile(r"^https?://(?:www\.)?aniplus\.co/episode/(\d+)")
SHOW_URL = re.compile(r"^https?://(?:www\.)?aniplus\.co/anime/(\d+)")


def page_data(html: str) -> str:
    """All Next.js data blocks of a page, decoded into one text."""
    out = []
    for chunk in re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S):
        try:
            out.append(json.loads('"' + chunk + '"'))
        except ValueError:
            continue
    return "".join(out)


def _int(pattern: str, text: str) -> int | None:
    m = re.search(pattern, text)
    return int(m.group(1)) if m else None


def parse_episode(html: str) -> dict:
    """{episode_id, anime_id, episode, anilist_id, mal_id, name} from an episode page."""
    d = page_data(html)
    return {
        "episode_id": _int(r'"episode_id":(\d+)', d),
        "anime_id": _int(r'"anime_id":(\d+)', d),
        "episode": _int(r'"episodeNumber":(\d+)', d),
        "anilist_id": _int(r'"anilistId":(\d+)', d),
        "mal_id": _int(r'"malId":(\d+)', d),
        "name": (re.search(r'"englishName":"([^"]*)"', d) or [None, None])[1],
    }


def parse_show(html: str, anime_id: int) -> dict:
    """{anime_id, anilist_id, mal_id, season, name, group, episodes: {number: url}, seasons: {season: anime_id}}
    anilist_id / mal_id are often null on aniplus (e.g. all "Tensei shitara Slime Datta Ken" seasons),
    so the library also matches by name + season number (library.Library._resolve)."""
    d = page_data(html)
    episodes = {}
    # an entry is one flat {...}; since mid-December 2026 without "anime_id" (the list is only this show's)
    for entry in re.findall(r'\{"episode_id":\d+[^{}]*\}', d):
        n, owner = _int(r'"episodeNumber":(\d+)', entry), _int(r'"anime_id":(\d+)', entry)
        if n is not None and owner in (None, anime_id):
            episodes[n] = f"{BASE}/episode/{_int(r'"episode_id":(\d+)', entry)}"
    seasons = {}
    for m in re.finditer(r'"animeId":(\d+),"seasonNumber":(\d+)', d):
        seasons[int(m.group(2))] = int(m.group(1))
    season = next((s for s, a in seasons.items() if a == anime_id), None)
    return {
        "anime_id": anime_id,
        "anilist_id": _int(r'"anilistId":(\d+)', d),
        "mal_id": _int(r'"malId":(\d+)', d),
        "season": season,
        "group": (re.search(r'"groupName":"([^"]*)"', d) or [None, None])[1],
        "name": (re.search(r'"englishName":"([^"]*)"', d) or [None, None])[1],
        "episodes": episodes,
        "seasons": seasons,
    }


def fetch(url: str, timeout: float = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def episode_info(url: str) -> dict:
    return parse_episode(fetch(url))


def show_info(anime_id: int) -> dict:
    return parse_show(fetch(f"{BASE}/anime/{anime_id}"), anime_id)
