"""TV shows and movies on this PC that aren't anime -> Trakt: linked by themselves when Trakt has exactly one
match, what was watched here sent once (never twice), anime never sent, posters fetched. Fake Trakt, no network."""
import shutil
import time

from helpers import WORK, check, finish

import trakt as trakt_api
from library import Library, show_key

DATA = WORK / "trakt_pc"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


class FakeTrakt:
    history, searched = [], []
    CATALOG = [
        {"kind": "show", "title": "Smallville", "year": 2001, "ids": {"trakt": 4580, "imdb": "tt0279600", "slug": "smallville"}},
        {"kind": "movie", "title": "Iron Man", "year": 2008, "ids": {"trakt": 1, "imdb": "tt0371746", "slug": "iron-man-2008"}},
        {"kind": "movie", "title": "Iron Man 2", "year": 2010, "ids": {"trakt": 2, "imdb": "tt1228705", "slug": "iron-man-2-2010"}},
        {"kind": "movie", "title": "Ghosted", "year": 2023, "ids": {"trakt": 31, "slug": "ghosted-2023"}},
        {"kind": "movie", "title": "Ghosted", "year": 2023, "ids": {"trakt": 32, "slug": "ghosted-2023-2"}},
        {"kind": "movie", "title": "The Wrong Paris", "year": 2025, "ids": {"trakt": 77, "slug": "the-wrong-paris-2025"}},
    ]

    def __init__(self, client_id, client_secret="", token=None, on_token=None):
        pass

    def search(self, text, kinds="show,movie"):
        FakeTrakt.searched.append(text)
        return [c for c in self.CATALOG if text.lower() in c["title"].lower() and c["kind"] in kinds]

    def mark_episode(self, tid, season, episode):
        FakeTrakt.history.append(("ep", tid, season, episode))

    def mark_movie(self, tid):
        FakeTrakt.history.append(("movie", tid))

    def watched_shows(self):
        return []

    def watched_movies(self):
        return [{"movie": {"title": "Dune", "year": 2021, "ids": {"trakt": 500, "slug": "dune-2021"}},
                 "last_watched_at": "2026-11-20T20:00:00Z", "plays": 1}]

    def show_progress(self, tid):
        return {}

    def images(self, kind, tid):
        return {"poster": f"https://img.example/{kind}-{tid}.jpg", "fanart": f"https://img.example/{kind}-{tid}-f.jpg"}


class L:
    msgs = []

    def library_changed(self):
        pass

    def library_message(self, t):
        L.msgs.append(t)


def wait(lib, cond, secs=5):
    t0 = time.time()
    while time.time() - t0 < secs:
        lib.poll()
        if cond():
            return True
        time.sleep(0.02)
    return False


lib = Library(DATA, listener=L(), trakt_client_id="cid", trakt_factory=FakeTrakt)
lib.trakt_token, lib.trakt_user = {"access_token": "t", "expires_in": 9e9, "created_at": time.time()}, {"name": "T"}


def F(path, series=None, season=None, episode=None, title=None, year=None):
    return {"path": path, "name": path.split("\\")[-1], "size": 1, "mtime": 0, "title": title or series,
            "year": year, "series": series, "season": season, "episode": episode}


lib.local_files = [
    F(r"C:\v\Smallville.S01E01.mkv", "Smallville", 1, 1, "Smallville S01E01"),
    F(r"C:\v\Smallville.S02E04.mkv", "Smallville", 2, 4, "Smallville S02E04"),
    F(r"C:\v\Iron.Man.2008.mkv", title="Iron Man", year=2008),
    F(r"C:\v\Iron.Man.2.2010.mkv", title="Iron Man 2", year=2010),
    F(r"C:\v\Ghosted.2023.mkv", title="Ghosted", year=2023),
    F(r"C:\v\The.Wrong.Paris.2025.mkv", title="The Wrong Paris", year=2025),
    F(r"C:\v\GMT20251108 Recording.mp4", title="GMT20251108 Recording"),
    F(r"C:\v\האביר הכבד S01E21.mkv", "האביר הכבד", 1, 21, "האביר הכבד S01E21"),
]
for pth in (r"C:\v\Smallville.S01E01.mkv", r"C:\v\Iron.Man.2008.mkv", r"C:\v\Ghosted.2023.mkv",
            r"C:\v\The.Wrong.Paris.2025.mkv", r"C:\v\האביר הכבד S01E21.mkv"):
    lib.local_progress[pth] = {"watched": True, "pos": 100, "dur": 100}
# a link made by hand for season 2 only, and a wrong one for an anime (as found on the PC on 2026-12-02)
lib.trakt_map = {show_key("Smallville", 2): {"kind": "show", "trakt": 4580, "title": "Smallville"},
                 show_key("האביר הכבד", 1): {"kind": "show", "trakt": 204141, "title": "A Knight of the Seven Kingdoms"}}

print("--- what counts")
shows, movies = lib.local_non_anime()
check("anime (Hebrew aniplus name) left out", "האביר הכבד" not in shows, str(list(shows)))
check("a video without a year isn't a movie (screen recording)", all(f["year"] for f in movies),
      str([f["title"] for f in movies]))
check("a season-2 link counts for season 1 of the same show",
      lib.trakt_for_file(lib.local_files[0]) == lib.trakt_map[show_key("Smallville", 2)])

print("\n--- sync")
lib.trakt_refresh()
check("sync done", wait(lib, lambda: lib.trakt_state == "idle"), lib.trakt_error)
check("only match on Trakt: linked by itself (Iron Man 2008, The Wrong Paris)",
      lib.trakt_map.get("movie|iron man", {}).get("trakt") == 1 and
      lib.trakt_map.get("movie|the wrong paris", {}).get("trakt") == 77, str(lib.trakt_map.keys()))
check("two movies with that name and year: not guessed (left for Link…)", "movie|ghosted" not in lib.trakt_map)
check("... and not searched again for a week", "movie|ghosted" in lib.trakt_tried)
check("Iron Man 2 linked to Iron Man 2, not Iron Man", lib.trakt_map.get("movie|iron man 2", {}).get("trakt") == 2)
sent = sorted(FakeTrakt.history, key=str)
check("watched here and linked: sent (Smallville S01E01, Iron Man, The Wrong Paris)",
      sent == sorted([("ep", 4580, 1, 1), ("movie", 1), ("movie", 77)], key=str), str(sent))
check("not watched (S02E04, Iron Man 2) not sent; anime never sent", not any(h[1] in (2, 204141) for h in sent)
      and ("ep", 4580, 2, 4) not in sent)
check("the user is told", any("Sent 3" in m for m in L.msgs), str(L.msgs))
check("movies watched on Trakt kept for the tab", [m["title"] for m in lib.trakt_movies] == ["Dune"])
check("posters for linked and watched items",
      lib.trakt_picture("movie", 1) == "https://img.example/movie-1.jpg" and lib.trakt_picture("movie", 500)
      and lib.trakt_picture("show", 4580))
check("Home card picture for a file on this PC", lib.picture_for_file(r"C:\v\Iron.Man.2008.mkv")
      == "https://img.example/movie-1.jpg")

print("\n--- again")
n, searched = len(FakeTrakt.history), len(FakeTrakt.searched)
lib.trakt_refresh()
wait(lib, lambda: lib.trakt_state == "idle")
check("nothing sent twice (a 2nd send = a 2nd play on Trakt)", len(FakeTrakt.history) == n, str(FakeTrakt.history[n:]))
check("nothing searched again", len(FakeTrakt.searched) == searched, str(FakeTrakt.searched[searched:]))
lib.local_progress[r"C:\v\Smallville.S02E04.mkv"] = {"watched": True, "pos": 100, "dur": 100}
lib.trakt_refresh()
wait(lib, lambda: lib.trakt_state == "idle")
check("newly watched: sent", FakeTrakt.history[n:] == [("ep", 4580, 2, 4)], str(FakeTrakt.history[n:]))
lib2 = Library(DATA, listener=L(), trakt_client_id="cid", trakt_factory=FakeTrakt)
check("what was sent is remembered after a restart", len(lib2.trakt_sent) == len(lib.trakt_sent) >= 4)
finish()
