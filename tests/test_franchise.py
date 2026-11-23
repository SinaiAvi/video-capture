"""Franchise grouping rules (offline, fake AniList relation graph). Same rules as the phone app."""
from helpers import check, finish  # noqa: F401  (sets up paths)

import franchise


def node(i, fmt, title, year, month=1, rel=(), status="FINISHED", eps=12):
    return {"id": i, "format": fmt, "status": status, "episodes": eps, "title": {"english": title},
            "startDate": {"year": year, "month": month}, "relations": [list(r) for r in rel], "fetched": 9e12}


# Dr. STONE-like main line with split seasons, a movie in the middle, a crossover and a music video
G = {
    1: node(1, "TV", "Rock", 2019, rel=[("SEQUEL", 2, "TV"), ("CHARACTER", 99, "TV"), ("OTHER", 98, "MUSIC")]),
    2: node(2, "TV", "Rock: Wars", 2021, rel=[("PREQUEL", 1, "TV"), ("SEQUEL", 3, "MOVIE")]),
    3: node(3, "MOVIE", "Rock: The Movie", 2022, rel=[("PREQUEL", 2, "TV"), ("SEQUEL", 4, "TV")]),
    4: node(4, "TV", "Rock: New World", 2023, rel=[("PREQUEL", 3, "MOVIE"), ("SEQUEL", 5, "TV")]),
    5: node(5, "TV", "Rock: New World Part 2", 2023, 10, rel=[("PREQUEL", 4, "TV"), ("SEQUEL", 6, "TV")]),
    6: node(6, "TV", "Rock: Future", 2025, rel=[("PREQUEL", 5, "TV"), ("SEQUEL", 7, "TV"), ("SIDE_STORY", 8, "OVA")]),
    7: node(7, "TV", "Rock: Future Cour 2", 2027, rel=[("PREQUEL", 6, "TV")], status="NOT_YET_RELEASED"),
    8: node(8, "OVA", "Rock: Extra", 2025, 6, rel=[("PARENT", 6, "TV")]),
    99: node(99, "TV", "Other Show", 2010, rel=[("CHARACTER", 1, "TV")]),
    98: node(98, "MUSIC", "Song", 2019),
    # a long-running show with lots of side stories (One Piece-like) - none of them are "missing seasons"
    50: node(50, "TV", "Pirates", 1999, rel=[("SIDE_STORY", 51 + k, "MOVIE") for k in range(20)], eps=1100),
}
for k in range(20):
    G[51 + k] = node(51 + k, "MOVIE", f"Pirates Film {k}", 2000 + k, rel=[("PARENT", 50, "TV")])

calls = []


def fetch(ids):
    calls.append(sorted(ids))
    return {i: dict(G[i]) for i in ids if i in G}


print("\n--- crawl")
cache = {}
franchise.crawl([6, 8, 50, 55], cache, fetch)
check("follows the whole prequel/sequel line beyond the list", {"1", "2", "3", "4", "5", "6", "7"} <= set(cache))
check("does not crawl crossovers", "99" not in cache and "98" not in cache)
check("reads the movies next to the main line (one hop, to suggest them)", "51" in cache and "70" in cache)
check("few requests (batched per step)", len(calls) <= 8, f"{len(calls)} requests")
n = len(calls)
franchise.crawl([6, 8, 50, 55], cache, fetch)
check("cached: no requests the second time", len(calls) == n)

print("\n--- grouping & labels")
gs = {g["title"]: g for g in franchise.group([6, 8, 50, 55], cache)}
check("two franchises (crossover not merged)", set(gs) == {"Rock", "Pirates"}, list(gs))
rock = gs["Rock"]
labels = {it["id"]: it["label"] for it in rock["items"]}
check("season numbering skips movies, Part 2 continues a season",
      labels[6] == "Season 4 · Part 1" and labels[8] == "OVA (2025)", labels)
miss = [m["label"] for m in rock["missing"]]
check("missing seasons listed with correct numbers",
      miss == ["Season 1", "Season 2", "Season 3 · Part 1", "Season 3 · Part 2", "Season 4 · Part 2"], miss)
check("movie in the middle is not a season", all(m["id"] != 3 for m in rock["missing"]))
check("announced season keeps its status", rock["missing"][-1]["status"] == "NOT_YET_RELEASED")
check("movies not on the list are suggested", [m["id"] for m in rock["movies"]] == [3]
      and rock["movies"][0]["label"] == "Movie (2022)", rock["movies"])
pir = gs["Pirates"]
check("listed movie isn't suggested again", 55 not in [m["id"] for m in pir["movies"]] and len(pir["movies"]) == 19)
check("side-story movie on the list joins the main show", {it["id"] for it in pir["items"]} == {50, 55}
      and [it["label"] for it in pir["items"]] == ["TV series", "Movie (2004)"])
check("side stories are never suggested as missing seasons", pir["missing"] == [])

check("a season with one entry has no part label (\"4th Season Part 1 & 2\")",
      franchise.number_seasons([{"id": 1, "title": {"romaji": "X"}},
                                {"id": 2, "title": {"romaji": "X 2nd Season Part 1 & 2"}}]) == {1: (1, None), 2: (2, None)})
check("items carry part, episode count and airing info", all("part" in i and "episodes" in i and "next_airing" in i
                                                             for i in rock["items"] + rock["missing"]))

check("one entry covering two parts is labelled so", franchise.part_text(
    {"title": {"romaji": "Tensei Shitara Slime Datta Ken 4th Season Part 1 & 2"}}, 1) == "Part 1 & 2")

print("\n--- names")
check("base name", franchise.base_name({"title": {"english": "JUJUTSU KAISEN Season 3: The Culling Game Part 1"}})
      == "JUJUTSU KAISEN")
check("zenpen/kouhen = part 1/2", franchise.part_number({"title": {"romaji": "Shimetsu Kaiyuu - Kouhen"}}) == 2)
finish()
