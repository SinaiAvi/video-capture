"""The app's own ID table for anime: one row per AniList entry with every other ID and name it is known by - its
MyAnimeList id (intro times), aniplus show page, Netflix show (+ season) and the names it was seen under (Hebrew
aniplus / file names, Netflix's English name, AniList titles). Built from what the app learned (nothing is fetched);
written to id_map.json (kept in backups) so a match made once is never made again by hand.

Used for: Netflix shows by their id (survives a title change), and a new season of a show already known by name
(the name of season 1 + the franchise's season order = season 2's AniList entry)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path


def norm(name: str) -> str:
    return re.sub(r"[\s\-–—_:.,!?'\"״׳]+", " ", (name or "").lower()).strip()


def build(lib) -> dict:
    """{anilist id: {mal, aniplus, netflix: ["showId|season"], names: [...]}}."""
    rows: dict[int, dict] = {}

    def row(mid) -> dict:
        return rows.setdefault(int(mid), {"mal": None, "aniplus": None, "netflix": [], "names": []})

    def name(mid, n):
        if n and n not in row(mid)["names"]:
            row(mid)["names"].append(n)
    for mid, e in lib.entries.items():
        m = e.get("media") or {}
        r = row(mid)
        r["mal"] = m.get("idMal") or r["mal"]
        t = m.get("title") or {}
        for n in (t.get("english"), t.get("romaji"), t.get("native"), *(m.get("synonyms") or [])):
            name(mid, n)
    for key, mid in lib.map.items():
        name(mid, key.rsplit("|", 1)[0])
    for mid, sh in lib.shows.items():
        row(mid)["aniplus"] = sh.get("anime_id")
        name(mid, sh.get("name"))
    for k, mid in (getattr(lib, "netflix_ids", {}) or {}).items():
        if k not in row(mid)["netflix"]:
            row(mid)["netflix"].append(k)
    return rows


def write(lib, path: Path) -> int:
    rows = build(lib)
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(json.dumps({str(k): v for k, v in sorted(rows.items())}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)
    return len(rows)


def next_season(lib, series: str, season: int) -> int | None:
    """AniList entry of `series` season `season`, when another season of it is already known by this name."""
    want = norm(series)
    known = [(int(k.rsplit("|", 1)[1]), mid) for k, mid in lib.map.items()
             if k.rsplit("|", 1)[0] == want and k.rsplit("|", 1)[1].isdigit()]
    for _s, mid in known:
        try:
            line = lib.season_line(mid)
        except Exception:   # noqa: BLE001
            continue
        hit = [i for i in line if i.get("season") == season and i.get("order") is not None]
        if hit:   # the first part of that season (Part 2 continues with its own numbers)
            return int(min(hit, key=lambda i: i["order"])["id"])
    return None
