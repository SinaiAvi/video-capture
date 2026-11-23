"""Franchise grouping from AniList's relation graph (not from titles).

The same rules are used by the phone app (FranchiseResolver.kt), so both show identical groups:

- Story relations join entries into one franchise: PREQUEL, SEQUEL, PARENT, SIDE_STORY, SUMMARY,
  ALTERNATIVE, SPIN_OFF. Ignored: CHARACTER (crossovers, music videos), OTHER, ADAPTATION, SOURCE...
- The "main line" is the PREQUEL/SEQUEL chain. It is followed beyond the user's list (bounded), so
  seasons are numbered correctly even when season 2 isn't on the list, and seasons that are out or
  announced but missing from the list can be suggested.
- Season numbers count TV / TV_SHORT entries of the main line in airing order. Movies, OVAs, specials
  and ONAs get their own labels and are placed in watch (airing) order.

fetch(ids) -> {id: node} is injected (AniList batch query), so the logic is testable offline.
A node: {id, format, status, episodes, title{romaji,english}, startDate{year,month,day},
         relations: [[relationType, id, format], ...], fetched}
"""

import re
import time

GROUP_RELATIONS = {"PREQUEL", "SEQUEL", "PARENT", "SIDE_STORY", "SUMMARY", "ALTERNATIVE", "SPIN_OFF"}
MAIN_RELATIONS = {"PREQUEL", "SEQUEL"}
SEASON_FORMATS = {"TV", "TV_SHORT"}
MAX_NODES = 400          # safety: never crawl more than this many entries
REFRESH_SECONDS = 7 * 86400

QUERY = """query ($ids: [Int], $page: Int) { Page(page: $page, perPage: 50) { pageInfo { hasNextPage }
  media(id_in: $ids, type: ANIME) { id format status episodes title { romaji english }
    startDate { year month day } coverImage { medium } nextAiringEpisode { episode airingAt }
    relations { edges { relationType node { id type format } } } } } }"""


def fetch_with(api):
    """fetch(ids) for an anilist.AniList client: batches of 50, one request per batch."""
    def fetch(ids):
        out = {}
        ids = list(ids)
        for i in range(0, len(ids), 50):
            page = api.query(QUERY, {"ids": ids[i:i + 50], "page": 1}, auth=False)["Page"]
            for m in page["media"]:
                out[m["id"]] = node_from_media(m)
        return out
    return fetch


def node_from_media(m: dict) -> dict:
    rel = [[e["relationType"], e["node"]["id"], e["node"].get("format")]
           for e in (m.get("relations") or {}).get("edges", []) if (e.get("node") or {}).get("type") == "ANIME"]
    return {"id": m["id"], "format": m.get("format"), "status": m.get("status"), "episodes": m.get("episodes"),
            "title": m.get("title") or {}, "startDate": m.get("startDate") or {},
            "cover": (m.get("coverImage") or {}).get("medium"), "next_airing": m.get("nextAiringEpisode"),
            "relations": rel, "fetched": time.time()}


def _date_key(node: dict) -> tuple:
    d = node.get("startDate") or {}
    return (d.get("year") or 9999, d.get("month") or 12, d.get("day") or 31, node["id"])


def crawl(list_ids, cache: dict, fetch, now: float | None = None) -> dict:
    """Make sure the cache holds every list entry and its whole main line. Returns the cache.
    cache: {str(id): node}. Stale nodes (older than a week) are refreshed."""
    now = now or time.time()
    want = {int(i) for i in list_ids}
    seen = set()
    rounds = 0
    while want and rounds < 15 and len(cache) < MAX_NODES:
        rounds += 1
        missing = [i for i in want if str(i) not in cache or now - cache[str(i)].get("fetched", 0) > REFRESH_SECONDS]
        if missing:
            for i, node in fetch(missing).items():
                cache[str(i)] = node
        seen |= want
        nxt = set()
        for i in want:
            node = cache.get(str(i))
            if not node:
                continue
            for rel, other, fmt in node["relations"]:
                if rel in MAIN_RELATIONS and other not in seen:
                    nxt.add(other)
        want = nxt
    # movies next to the main line (side stories / parent links), one hop only: suggested, never crawled from
    movies = set()
    for i in seen:
        node = cache.get(str(i))
        for rel, other, fmt in (node or {}).get("relations", []):
            if rel in GROUP_RELATIONS and fmt == "MOVIE":
                movies.add(other)
    missing = [i for i in movies if str(i) not in cache or now - cache[str(i)].get("fetched", 0) > REFRESH_SECONDS]
    missing = missing[:max(0, MAX_NODES - len(cache))]
    if missing:
        for i, node in fetch(missing).items():
            cache[str(i)] = node
    return cache


class _UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def base_name(node: dict) -> str:
    """Series name without season/part words: "Jujutsu Kaisen: Shimetsu Kaiyuu - Zenpen" -> "Jujutsu Kaisen"."""
    t = node.get("title") or {}
    for name in (t.get("english"), t.get("romaji")):
        if not name:
            continue
        b = re.split(r":| - | – |\(", name)[0]
        b = re.sub(r"(?i)\b(\d+(st|nd|rd|th)\s+season|season\s*\d+|part\s*\d+|cour\s*\d+|final\s+season|"
                   r"the\s+movie|movie)\b", " ", b)
        b = re.sub(r"\s+", " ", b).strip(" -–,.")
        if len(b) >= 2:
            return b
    return t.get("english") or t.get("romaji") or f"#{node.get('id')}"


def part_number(node: dict) -> int | None:
    """Part/cour of a split season: "Part 2", "Cour 3", "Kouhen" (second half) -> 2, "Zenpen" -> 1."""
    t = " ".join(x for x in (node.get("title") or {}).values() if x)
    m = re.search(r"(?i)\b(part|cour)\s*(\d+)", t)
    if m:
        return int(m.group(2))
    if re.search(r"(?i)\bkouhen\b|second half", t):
        return 2
    if re.search(r"(?i)\bzenpen\b|first half", t):
        return 1
    return None


def part_text(node: dict, part: int) -> str:
    """"Part 2", or "Part 1 & 2" when one entry covers two parts (Slime "4th Season Part 1 & 2")."""
    t = " ".join(x for x in (node.get("title") or {}).values() if x)
    m = re.search(r"(?i)\b(?:part|cour)\s*(\d+)\s*(?:&|and|\+)\s*(\d+)", t)
    return f"Part {m.group(1)} & {m.group(2)}" if m and int(m.group(1)) == part else f"Part {part}"


def number_seasons(seasons: list[dict]) -> dict[int, tuple[int, int | None]]:
    """{id: (season, part)} for main-line TV entries in airing order. A "Part 2+" entry continues the
    season before it (Dr. STONE Science Future Cour 3 = Season 4 Part 3, not Season 7)."""
    out, season = {}, 0
    for n in seasons:
        part = part_number(n)
        if part and part >= 2 and season:
            out[n["id"]] = (season, part)
        else:
            season += 1
            out[n["id"]] = (season, part)
    # a season split into parts: its first entry is "Part 1" even without it in the title; a season with
    # one entry has no part label (e.g. "4th Season Part 1 & 2" is one entry = Season 4)
    count: dict[int, int] = {}
    for s, _p in out.values():
        count[s] = count.get(s, 0) + 1
    for i, (s, p) in out.items():
        out[i] = (s, (p or 1) if count[s] > 1 else None)
    return out


def group(list_ids, cache: dict) -> list[dict]:
    """Franchise groups for the user's list, in no particular order.
    [{id, title, root, items: [{id, label, on_list, order, format, year}], missing: [...same...]}]
    items = list entries in watch order; missing = main-line seasons (TV) not on the list;
    movies = movies of the franchise (fetched one hop from the main line) not on the list."""
    on_list = {int(i) for i in list_ids}
    uf = _UF()
    for key, node in cache.items():
        uf.find(node["id"])
        for rel, other, fmt in node["relations"]:
            if rel in GROUP_RELATIONS and (str(other) in cache or other in on_list):
                uf.union(node["id"], other)
    comps: dict[int, set] = {}
    for i in on_list:
        comps.setdefault(uf.find(i), set()).add(i)
    groups = []
    for root, members in comps.items():
        comp = {int(k) for k in cache if uf.find(int(k)) == root} | members
        nodes = {i: cache.get(str(i)) or {"id": i, "format": None, "title": {}, "startDate": {}, "relations": []}
                 for i in comp}
        # main line = PREQUEL/SEQUEL-connected part that contains the earliest TV season of a list entry
        main = _main_line(nodes, members)
        seasons = sorted((n for i, n in nodes.items() if i in main and n.get("format") in SEASON_FORMATS),
                         key=_date_key)
        season_no = number_seasons(seasons)
        first = seasons[0] if seasons else min((nodes[i] for i in members), key=_date_key)

        def label(n):
            fmt = n.get("format")
            year = (n.get("startDate") or {}).get("year")
            if n["id"] in season_no and len(seasons) == 1:
                return "TV series"
            if n["id"] in season_no:
                sn, part = season_no[n["id"]]
                return f"Season {sn}" + (f" · {part_text(n, part)}" if part else "")
            name = {"MOVIE": "Movie", "OVA": "OVA", "ONA": "ONA", "SPECIAL": "Special", "TV_SHORT": "Short",
                    "MUSIC": "Music"}.get(fmt, "Related")
            if n["id"] not in main and any(r == "SPIN_OFF" for r, o, f in n["relations"]):
                name = "Spin-off"
            return f"{name}{f' ({year})' if year else ''}"

        def item(n):
            return {"id": n["id"], "label": label(n), "season": season_no.get(n["id"], (None, None))[0],
                    "part": season_no.get(n["id"], (None, None))[1], "episodes": n.get("episodes"),
                    "next_airing": n.get("next_airing"), "start": n.get("startDate") or {},
                    "format": n.get("format"),
                    "year": (n.get("startDate") or {}).get("year"), "status": n.get("status"),
                    "order": _date_key(n), "on_list": n["id"] in on_list, "title": n.get("title") or {}}

        items = sorted((item(nodes[i]) for i in members), key=lambda x: x["order"])
        missing = [item(n) for n in seasons if n["id"] not in on_list]
        movies = sorted((item(n) for i, n in nodes.items() if i not in on_list and n.get("format") == "MOVIE"),
                        key=lambda x: x["order"])
        groups.append({"id": first["id"], "title": base_name(first), "root": first["id"],
                       "items": items, "missing": missing, "movies": movies})
    return groups


def _main_line(nodes: dict, members: set) -> set:
    adj: dict[int, set] = {}
    for i, n in nodes.items():
        for rel, other, fmt in n.get("relations") or []:
            if rel in MAIN_RELATIONS and other in nodes:
                adj.setdefault(i, set()).add(other)
                adj.setdefault(other, set()).add(i)
    starts = [i for i in members if nodes[i].get("format") in SEASON_FORMATS] or list(members)
    seen, stack = set(), list(starts)
    while stack:
        i = stack.pop()
        if i in seen:
            continue
        seen.add(i)
        stack += adj.get(i, ())
    return seen
