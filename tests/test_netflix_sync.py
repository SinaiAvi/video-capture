"""Netflix watching of every profile -> AniList (anime, furthest episode) and Trakt (the rest, with when it was
watched): each episode once across profiles, numbers from Netflix's season lists, unknown shows wait for a link,
anime is never linked to Trakt, nothing sent twice. Fake Trakt and AniList - no network."""
import shutil
import time

from helpers import WORK, check, finish

import netflix
from library import Library, show_key

DATA = WORK / "netflix_sync"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)

now = int(time.time() * 1000)
H = 3600 * 1000


class FakeTrakt:
    batches, searched = [], []
    CATALOG = [{"kind": "show", "title": "The Crown", "year": 2016, "ids": {"trakt": 900, "slug": "the-crown"},
                "genres": ["drama"]},
               {"kind": "show", "title": "Frieren", "year": 2023, "ids": {"trakt": 901, "slug": "frieren"},
                "genres": ["anime", "fantasy"]},
               {"kind": "movie", "title": "Glass Onion", "year": 2022, "ids": {"trakt": 902, "slug": "glass-onion"},
                "genres": ["comedy"]}]

    def __init__(self, *a, **k):
        pass

    def search(self, text, kinds="show,movie"):
        FakeTrakt.searched.append(text)
        return [c for c in self.CATALOG if text.lower() == c["title"].lower() and c["kind"] in kinds]

    def add_history(self, marks):
        FakeTrakt.batches.append([dict(m) for m in marks])

    def watched_shows(self):
        return []

    def watched_movies(self):
        return []

    def show_progress(self, tid):
        return {}

    def images(self, kind, tid):
        return {}


class L:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


def wait(lib, cond, secs=5):
    t0 = time.time()
    while time.time() - t0 < secs:
        lib.poll()
        if cond():
            return True
        time.sleep(0.02)
    return False


# --- Netflix side: two profiles, the same Smallville episode by both; episode numbers from the season lists
nf = netflix.NetflixHistory(DATA, "2026-01-01")
nf.merge({"profiles": [
    {"guid": "A", "name": "אבי", "items": [
        {"t": now - 5 * H, "id": 501, "title": "Spirit", "show": "Smallville", "showId": 50, "season": "Season 4"},
        {"t": now - 4 * H, "id": 705, "title": "Ep 5", "show": "Vinland Saga", "showId": 70, "season": "Season 2"},
        {"t": now - 3 * H, "id": 950, "title": "Glass Onion", "show": "", "showId": None, "season": ""},
        {"t": now - 2 * H, "id": 801, "title": "Ep 1", "show": "The Crown", "showId": 80, "season": "Season 1"},
        {"t": now - 2 * H, "id": 811, "title": "Ep 1", "show": "Frieren", "showId": 81, "season": "Season 1"}]},
    {"guid": "D", "name": "דנה", "items": [
        {"t": now - 1 * H, "id": 501, "title": "Spirit", "show": "Smallville", "showId": 50, "season": "Season 4"},
        {"t": now - 1 * H, "id": 707, "title": "Ep 7", "show": "Vinland Saga", "showId": 70, "season": "Season 2"},
        {"t": now - 1 * H, "id": 999, "title": "?", "show": "Unnumbered", "showId": 99, "season": "Season 1"}]}],
    "shows": {"50": {"501": [4, 1]}, "70": {"705": [2, 5], "707": [2, 7]}, "80": {"801": [1, 1]},
              "81": {"811": [1, 1]}}})
eps, movies = nf.watched()
sv = [x for x in eps if x["show"] == "Smallville"]
check("an episode both profiles watched is one, at the latest time", len(sv) == 1 and sv[0]["t"] == now - 1 * H, str(sv))
check("episode numbers from Netflix's season lists", sorted((x["show"], x["s"], x["e"]) for x in eps)
      == [("Frieren", 1, 1), ("Smallville", 4, 1), ("The Crown", 1, 1), ("Vinland Saga", 2, 5), ("Vinland Saga", 2, 7)],
      str(eps))
check("a show Netflix gave no numbers for is left out (not guessed)", not any(x["show"] == "Unnumbered" for x in eps))
check("movies", [m["title"] for m in movies] == ["Glass Onion"])
check("the next sync doesn't ask for those shows' numbers again", sorted(nf.new_job()["known"]) == ["50", "70", "80", "81"])

# --- Library side
lib = Library(DATA, listener=L(), trakt_client_id="cid", trakt_factory=FakeTrakt)
lib.trakt_token, lib.trakt_user = {"access_token": "t", "expires_in": 9e9, "created_at": time.time()}, {"name": "T"}
lib.trakt_map = {show_key("Smallville", 2): {"kind": "show", "trakt": 4580, "title": "Smallville"},
                 "movie|glass onion": {"kind": "movie", "trakt": 902, "title": "Glass Onion"}}
lib.entries = {163: {"status": "CURRENT", "progress": 3,
                     "media": {"id": 163, "title": {"english": "Vinland Saga Season 2", "romaji": "Vinland Saga Season 2"},
                               "episodes": 24, "format": "TV", "synonyms": []}}}
marked = []
lib._mark = lambda mid, ep, label, **k: marked.append((mid, ep)) or ""
lib.in_season = lambda mid, ep: (mid, ep)
relinked = []
lib.on_trakt_linked = lambda: relinked.append(1) or lib.netflix_import(*nf.watched())
msg = lib.netflix_import(eps, movies)
check("anime: AniList progress to the furthest episode anyone watched, once", marked == [(163, 7)], str(marked))
check("wait for the Trakt sync", wait(lib, lambda: lib.trakt_state == "idle" and FakeTrakt.batches))
wait(lib, lambda: False, 1.5)
sent = [m for b in FakeTrakt.batches for m in b]
sm = [m for m in sent if m["trakt"] == 4580]
check("Trakt: Smallville S04E01 once, with the time it was watched (a link to season 2 covers season 4)",
      len(sm) == 1 and sm[0]["season"] == 4 and sm[0]["episode"] == 1 and sm[0]["at"] == now - 1 * H, str(sm))
check("Trakt: the movie, with its time", any(m["trakt"] == 902 and m["at"] == now - 3 * H for m in sent), str(sent))
check("in one batch, not a request per episode", len(FakeTrakt.batches) <= 2, str(len(FakeTrakt.batches)))
check("an unknown show (exactly one match on Trakt) is linked by itself, then sent",
      lib.trakt_map.get(show_key("The Crown", 1), {}).get("trakt") == 900 and any(m["trakt"] == 900 for m in sent)
      and relinked, str(lib.trakt_map.keys()))
check("a Trakt show tagged 'anime' is not linked to Trakt - it waits for an AniList link",
      show_key("Frieren", 1) not in lib.trakt_map and show_key("Frieren", 1) in lib.unmatched)
n = len(sent)
lib.netflix_import(*nf.watched())
wait(lib, lambda: lib.trakt_state == "idle", 3)
check("the same history again: nothing sent twice", len([m for b in FakeTrakt.batches for m in b]) == n
      and marked == [(163, 7)])
finish()
