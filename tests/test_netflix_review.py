"""Netflix -> AniList / Trakt: automatically, "ask me first" (a review list: send / leave out) or off; the watch log
filled once with past watches (files on this PC, each Netflix profile) and the year of everything watched."""
import shutil
import time
from datetime import datetime

from helpers import WORK, check, finish

import stats
from library import Library, show_key

DATA = WORK / "netflix_review"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


class L:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


lib = Library(DATA, listener=L())
lib.trakt_map = {show_key("Smallville", 1): {"kind": "show", "trakt": 4580, "title": "Smallville"},
                 "movie|iron man": {"kind": "movie", "trakt": 1, "title": "Iron Man"}}
lib.map[show_key("Frieren", 1)] = 154587
lib.entries[154587] = {"id": 1, "mediaId": 154587, "status": "CURRENT", "progress": 2,
                       "media": {"id": 154587, "title": {"english": "Frieren"}, "episodes": 28}}
marked = []
lib.set_progress = lambda mid, p, st=None, m=None: marked.append((mid, p))
NOW = int(time.time() * 1000)
eps = [{"show": "Smallville", "showId": 1, "s": 1, "e": 3, "t": NOW - 3600_000, "who": ["אבי"]},
       {"show": "Frieren", "showId": 2, "s": 1, "e": 5, "t": NOW - 7200_000, "who": ["דנה"]}]
movies = [{"title": "Iron Man", "id": 9, "t": NOW - 86400_000, "who": ["אבי", "דנה"]}]

print("--- ask me first")
lib.netflix_mode = lambda: "review"
msg = lib.netflix_import(eps, movies)
check("nothing sent", not marked and not lib.trakt_pending, str(lib.trakt_pending))
check("three waiting for the OK", len(lib.netflix_review) == 3 and "3 watches waiting" in msg, msg)
check("... each says where it goes", sorted(r["to"] for r in lib.netflix_review) == ["AniList", "Trakt", "Trakt"])
lib.netflix_import(eps, movies)
check("imported again: not listed twice (each handled once)", len(lib.netflix_review) == 3)
i_frieren = next(i for i, r in enumerate(lib.netflix_review) if r["to"] == "AniList")
i_movie = next(i for i, r in enumerate(lib.netflix_review) if r["label"] == "Iron Man")
msg = lib.netflix_review_done([i_frieren], [i_movie])
check("sent: Frieren to AniList, up to episode 5", marked == [(154587, 5)], str(marked))
check("left out: Iron Man never sent", not any(m.get("trakt") == 1 for m in lib.trakt_pending))
check("the rest still waits (Smallville)", [r["label"] for r in lib.netflix_review] == ["Smallville S01E03"], msg)
lib2 = Library(DATA, listener=L())
check("the list is kept after a restart", len(lib2.netflix_review) == 1)
lib.netflix_review_done([0], [])
check("Smallville sent to Trakt with when it was watched",
      any(m.get("trakt") == 4580 and m.get("at") == NOW - 3600_000 for m in lib.trakt_pending), str(lib.trakt_pending))

print("\n--- off / automatic")
lib.netflix_mode = lambda: "off"
lib.trakt_pending.clear()
marked.clear()
lib.netflix_import([{"show": "Smallville", "showId": 1, "s": 1, "e": 4, "t": NOW, "who": ["אבי"]}], [])
check("off: nothing sent, nothing listed", not lib.trakt_pending and not lib.netflix_review and not marked)
check("... still in the watch log", any(e["e"] == 4 and e["source"] == "Netflix" for e in lib.watch_log.events()))
lib.netflix_mode = lambda: "auto"
lib.netflix_import([{"show": "Smallville", "showId": 1, "s": 1, "e": 5, "t": NOW, "who": ["אבי"]}], [])
check("automatic: sent at once", any(m.get("episode") == 5 for m in lib.trakt_pending), str(lib.trakt_pending))

print("\n--- the log filled once with earlier watches")


class NF:
    profiles = {"g1": {"name": "דנה_1", "items": [{"t": NOW - 30 * 86400_000, "show": "Wednesday", "showId": 7,
                                                   "id": 70}]},
                "g2": {"name": "אבי", "items": [{"t": NOW - 40 * 86400_000, "title": "Glass Onion", "id": 80}]}}
    shows = {"7": {"70": [1, 2]}}


lib3 = Library(DATA / "x", listener=L())
lib3.local_progress = {r"C:\v\Iron.Man.2008.mkv": {"watched": True, "updated": time.time() - 5 * 86400,
                                                   "player": "VLC"},
                       r"C:\v\Lost.S01E04.mkv": {"watched": True, "updated": time.time() - 6 * 86400},
                       r"C:\v\Lost.S01E05.mkv": {"watched": False, "updated": time.time()}}
n = lib3.fill_watch_log(NF())
ev = lib3.watch_log.events()
check("files watched here + every profile's Netflix history", n == 4, str(ev))
check("with their own times and people (דנה_1 as דנה)",
      any(e["title"] == "Wednesday" and e["who"] == ["דנה"] and e["s"] == 1 and e["e"] == 2 for e in ev)
      and any(e["title"] == "Iron Man" and e["source"] == "VLC" for e in ev), str(ev))
check("only once", lib3.fill_watch_log(NF()) == 0)

print("\n--- the year")
r = stats.watch_review(ev + lib.watch_log.events(), datetime.now().year)
print(" ", {k: r[k] for k in ("total", "episodes", "movies", "who", "sources", "top")})
check("counts episodes and movies", r["episodes"] >= 3 and r["movies"] >= 2)
check("who: Netflix profiles + this PC", dict(r["who"]).get("דנה") and dict(r["who"]).get("this PC"))
check("where: Netflix and the PC's players", dict(r["sources"]).get("Netflix") and dict(r["sources"]).get("VLC"))
check("an estimate of hours", r["hours"] > 3)
check("another year: empty", stats.watch_review(ev, 1999)["total"] == 0)
finish()
