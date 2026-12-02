"""Trakt (TV & movies): device sign-in, watched routing from other sites, one-time matching, retry queue,
plus subtitle helpers. Fake Trakt - no network, no real account. Runs in tests/_work."""
import shutil
import time

from helpers import WORK, check, finish

import library
import subtitles
import trakt as trakt_api
from library import Library, show_key

DATA = WORK / "trakt"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


class FakeTrakt:
    approved = False
    online = True
    history = []          # what was marked
    watched = []          # /sync/watched/shows
    CATALOG = [{"kind": "show", "title": "Breaking Bad", "year": 2008,
                "ids": {"trakt": 1388, "imdb": "tt0903747", "slug": "breaking-bad"}},
               {"kind": "movie", "title": "Inception", "year": 2010,
                "ids": {"trakt": 16662, "imdb": "tt1375666", "slug": "inception-2010"}}]

    def __init__(self, client_id, client_secret="", token=None, on_token=None):
        self.client_id, self.token = client_id, token

    def _net(self):
        if not FakeTrakt.online:
            raise trakt_api.TraktError("No connection to Trakt")

    def device_code(self):
        return {"device_code": "dev", "user_code": "ABCD1234", "verification_url": "https://trakt.tv/activate",
                "interval": 5}

    def poll_token(self, code):
        return {"access_token": "t", "refresh_token": "r", "expires_in": 7776000,
                "created_at": int(time.time())} if FakeTrakt.approved else None

    def me(self):
        return {"name": "Tester", "username": "tester", "slug": "tester"}

    def search(self, text, kinds="show,movie"):
        return [c for c in self.CATALOG if text.lower() in c["title"].lower() and c["kind"] in kinds]

    def mark_episode(self, tid, season, episode):
        self._net()
        FakeTrakt.history.append(("ep", tid, season, episode))

    def mark_movie(self, tid):
        self._net()
        FakeTrakt.history.append(("movie", tid))

    def watched_shows(self):
        self._net()
        return FakeTrakt.watched

    def watched_movies(self):
        self._net()
        return []

    def images(self, kind, tid):
        return {"poster": f"https://img.example/{kind}-{tid}.jpg"}

    def show_progress(self, tid):
        return {"aired": 62, "completed": 2, "next_episode": {"season": 1, "number": 3, "title": "...And the Bag's in the River"}}


class L:
    def __init__(self):
        self.msgs = []

    def library_changed(self):
        pass

    def library_message(self, t):
        self.msgs.append(t)


def wait(lib, cond, secs=5):
    t0 = time.time()
    while time.time() - t0 < secs:
        lib.poll()
        if cond():
            return True
        time.sleep(0.02)
    return False


ls = L()
lib = Library(DATA, listener=ls, trakt_client_id="cid", trakt_factory=FakeTrakt)

print("\n--- connect (device code)")
codes, results = [], []
lib.trakt_start(lambda info, err: codes.append(info))
wait(lib, lambda: codes)
check("code shown to the user", codes and codes[0]["user_code"] == "ABCD1234")
lib.trakt_poll("dev", lambda ok, err=None: results.append(ok))
wait(lib, lambda: results)
check("waits until approved", results == [False] and not lib.trakt_signed_in)
FakeTrakt.approved = True
lib.trakt_poll("dev", lambda ok, err=None: results.append(ok))
check("connected after approval", wait(lib, lambda: lib.trakt_signed_in) and lib.trakt_user["username"] == "tester")
check("token stored encrypted", '"t"' not in (DATA / "trakt_account.json").read_text())

print("\n--- an episode on another site -> match once -> Trakt")
url = "https://example-tv.site/watch/bb-1-2"
msg = lib.watched(url, "Breaking Bad S01E02 - Example TV")
check("unknown show waits for matching", show_key("Breaking Bad", 1) in lib.unmatched, msg)
lib.match_trakt("Breaking Bad", 1, dict(FakeTrakt.CATALOG[0], _trakt=True))
check("matched episode marked on Trakt", wait(lib, lambda: ("ep", 1388, 1, 2) in FakeTrakt.history))
msg = lib.watched(url, "Breaking Bad S01E03 - Example TV")
check("next episodes go to Trakt automatically", wait(lib, lambda: ("ep", 1388, 1, 3) in FakeTrakt.history), msg)
check("not sent to AniList", not lib.pending)

print("\n--- movies (long video without an episode number)")
check("short clip ignored", lib.watched("https://x.site/v", "Funny cats", duration=300) == "")
check("YouTube ignored", lib.watched("https://www.youtube.com/watch?v=1", "Inception", duration=8000) == "")
msg = lib.watched("https://x.site/inception", "Inception", duration=8800)
check("long video -> match as a movie", "movie|inception" in lib.unmatched, msg)
lib.match_trakt("Inception", None, dict(FakeTrakt.CATALOG[1], _trakt=True))
check("movie marked watched", wait(lib, lambda: ("movie", 16662) in FakeTrakt.history))

print("\n--- offline -> kept and sent later")
FakeTrakt.online = False
lib.watched(url, "Breaking Bad S01E04 - Example TV")
wait(lib, lambda: lib.trakt_state == "error")
check("kept while offline", any(m["episode"] == 4 for m in lib.trakt_pending))
FakeTrakt.online = True
FakeTrakt.watched = [{"show": {"title": "Breaking Bad", "year": 2008, "status": "ended",
                               "ids": {"trakt": 1388, "imdb": "tt0903747", "slug": "breaking-bad"}},
                      "last_watched_at": "2026-11-23T10:00:00.000Z"}]
lib.trakt_refresh()
check("sent on next refresh", wait(lib, lambda: ("ep", 1388, 1, 4) in FakeTrakt.history and not lib.trakt_pending))
check("shows in progress read (next episode)", lib.trakt_shows and lib.trakt_shows[0]["next"]["number"] == 3)

print("\n--- AniList shows still go to AniList")
lib.map[show_key("תלתן שחור", 2)] = 99
lib.entries[99] = {"id": 1, "mediaId": 99, "status": "CURRENT", "progress": 1, "media": {"id": 99, "episodes": 12,
                                                                                         "title": {"english": "BC"}}}
n = len(FakeTrakt.history)
lib.watched("https://other.site/x", "תלתן שחור עונה 2 פרק 2")
check("anime match wins over Trakt", lib.entries[99]["progress"] == 2 and len(FakeTrakt.history) == n)

print("\n--- subtitles")
check("subtitle ranking prefers the file's release",
      subtitles.rank([{"name": "Show.S01E01.720p.WEB-AAA"}, {"name": "Show.S01E01.1080p.BluRay-REWARD"}],
                     "Show.S01E01.1080p.BluRay-REWARD.mkv")[0]["name"].endswith("REWARD"))
v = DATA / "Show S01E01.mkv"
v.write_bytes(b"x")
p1 = subtitles.save_next_to(v, "a.srt", b"one", "he")
p2 = subtitles.save_next_to(v, "b.srt", b"two", "he")
check("saved next to the video, never overwriting a different file",
      p1.name == "Show S01E01.he.srt" and p2.name == "Show S01E01.he.2.srt" and p1.read_bytes() == b"one")
finish()
