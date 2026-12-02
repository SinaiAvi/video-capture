"""The watch log (every watch, every source, noted once) and Trakt live scrobbling from the PC player (start /
pause / stop; the stop marks it watched instead of a 2nd history entry; anime never scrobbled). Fake Trakt."""
import shutil
import time

from helpers import WORK, check, finish

import scrobble
import watch_log
from library import Library, show_key

DATA = WORK / "watch_log"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)

print("--- the log itself")
wl = watch_log.WatchLog(DATA / "w.jsonl")
check("first watch noted", wl.add("show", "Smallville", 1, 1, "Video Capture player"))
check("same episode, same source, an hour later: the same watch", not wl.add("show", "Smallville", 1, 1,
                                                                          "Video Capture player",
                                                                          when=time.time() + 3600))
check("... from another source: noted (watched again on the phone)", wl.add("show", "Smallville", 1, 1, "phone / TV"))
check("a day later: a re-watch, noted", wl.add("show", "Smallville", 1, 1, "Video Capture player",
                                               when=time.time() + 86400))
wl2 = watch_log.WatchLog(DATA / "w.jsonl")
check("after an app restart the recent ones are still known", not wl2.add("show", "Smallville", 1, 1, "phone / TV"))
(DATA / "w.jsonl").open("a", encoding="utf-8").write('{"t": 5, "kind": "sho')   # a line cut by a crash
ev = wl2.events()
check("read back oldest first, a cut line skipped", len(ev) == 3 and ev[0]["t"] <= ev[-1]["t"], str(ev))
s = wl2.summary()
check("summary per source", s["by_source"] == {"Video Capture player": 2, "phone / TV": 1}, str(s))


class FakeTrakt:
    history, scrobbles = [], []
    fail_stop = False

    def __init__(self, *a, **k):
        pass

    def scrobble(self, action, item, progress):
        if action == "stop" and FakeTrakt.fail_stop:
            raise RuntimeError("No connection to Trakt")
        FakeTrakt.scrobbles.append((action, item.get("episode") or item.get("movie"), progress))
        return {"action": action}

    def add_history(self, marks):
        FakeTrakt.history += marks
        return {}

    def search(self, *a, **k):
        return []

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


lib = Library(DATA, listener=L(), trakt_client_id="cid", trakt_factory=FakeTrakt)
lib.trakt_token, lib.trakt_user = {"access_token": "t", "expires_in": 9e9, "created_at": time.time()}, {"name": "T"}
lib.trakt_map = {show_key("Smallville", 1): {"kind": "show", "trakt": 4580, "title": "Smallville"},
                 "movie|iron man": {"kind": "movie", "trakt": 1, "title": "Iron Man"}}
SV, IM, AN = r"C:\v\Smallville.S01E02.mkv", r"C:\v\Iron.Man.2008.mkv", r"C:\v\Frieren S01E03.mkv"
lib.local_files = [{"path": SV, "series": "Smallville", "season": 1, "episode": 2, "title": "Smallville"},
                   {"path": IM, "series": None, "season": None, "episode": None, "title": "Iron Man", "year": 2008}]
lib.file_episode = lambda p: (154587, 3) if p == AN else None    # an AniList episode = anime
sc = scrobble.Scrobbler(lib)
lib.scrobbler = sc

print("\n--- scrobbling")
T = 1_000_000.0
sc.position(SV, 60, 2400, T)
check("playing: start sent", wait(lib, lambda: FakeTrakt.scrobbles) and FakeTrakt.scrobbles[0][0] == "start"
      and FakeTrakt.scrobbles[0][1] == {"season": 1, "number": 2}, str(FakeTrakt.scrobbles))
sc.position(SV, 65, 2400, T + 5)
sc.tick(T + 10)
check("still playing: nothing more sent", len(sc.sent) == 1, str(sc.sent))
sc.tick(T + 30)
check("no position for 15 s (paused / closed): pause sent", sc.sent[-1][0] == "pause", str(sc.sent))
sc.position(SV, 70, 2400, T + 100)
check("playing again: start again", sc.sent[-1][0] == "start")
sc.position(SV, 2300, 2400, T + 200)
n_hist = len(lib.trakt_pending)
msg = lib.local_watched(SV, 2400, "Video Capture player")
check("watched at the end: the stop marks it (>= 80%)", sc.sent[-1][0] == "stop" and sc.sent[-1][2] >= 80, str(sc.sent))
check("... and no 2nd history entry for it", len(lib.trakt_pending) == n_hist and
      not any(m.get("episode") == 2 for m in lib.trakt_pending), str(lib.trakt_pending))
check("... the user is told it's marked", "Smallville" in msg and "Trakt" in msg, msg)
wait(lib, lambda: len(FakeTrakt.scrobbles) >= 4)
sc.position(SV, 2350, 2400, T + 210)
check("after the stop: no new start for the same play", sc.sent[-1][0] == "stop")

FakeTrakt.fail_stop = True
sc.position(IM, 100, 7200, T + 300)
sc.position(IM, 7000, 7200, T + 400)
lib.local_watched(IM, 7200, "Video Capture player")
check("the stop fails (no connection): the usual history mark is added instead",
      wait(lib, lambda: any(m.get("kind") == "movie" and m.get("trakt") == 1 for m in
                            lib.trakt_pending + FakeTrakt.history)), str(lib.trakt_pending))
FakeTrakt.fail_stop = False

k = len(sc.sent)
sc.position(AN, 60, 1420, T + 500)
check("anime is never scrobbled (AniList)", len(sc.sent) == k)
sc2 = scrobble.Scrobbler(lib, enabled=lambda: False)
sc2.position(SV, 60, 2400, T)
check("switched off in Settings: nothing", not sc2.sent)

print("\n--- the library notes every watch")
ev = lib.watch_log.events()
check("PC player watches noted with their source",
      any(e["title"] == "Smallville" and e["e"] == 2 and e["source"] == "Video Capture player" for e in ev)
      and any(e["title"] == "Iron Man" and e["kind"] == "movie" for e in ev), str(ev))
lib.watched("", "Some Show S01E05", "VLC", 1400)
check("an unknown show is noted too (linked later, not noted twice)",
      any(e["kind"] == "unlinked" and e["title"] == "Some Show" and e["e"] == 5 for e in lib.watch_log.events()))
lib.netflix_import([{"show": "Smallville", "showId": 9, "s": 1, "e": 7, "t": int((time.time() - 86400) * 1000),
                     "who": ["אבי", "דנה"]}], [])
nf = [e for e in lib.watch_log.events() if e["source"] == "Netflix"]
check("Netflix: noted with who watched and when (not now)", nf and nf[0]["who"] == ["אבי", "דנה"]
      and abs(nf[0]["t"] - (time.time() - 86400)) < 5, str(nf))
finish()
