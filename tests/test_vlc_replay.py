"""Finished movies stay finished after a restart: VLC's recent-files list isn't taken for new watching on every app
start, the ones already flipped back are restored once, and a really new VLC position still counts."""
import shutil

from helpers import WORK, check, finish

import local_library as LL
from library import Library, ppath

DATA = WORK / "vlc_replay"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


class L:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


def movie(name):
    f = DATA / name
    f.write_bytes(b"x")
    LL._durations[str(f)] = 6000.0
    return str(f)


thor, hulk, net, fresh = (movie(n) for n in ("Thor.2011.1080p.mp4", "Hulk.2008.1080p.mp4", "Ghosted.2023.1080p.mkv",
                                            "Iron.Man.2008.1080p.mp4"))
name = lambda p: p.rsplit("\\", 1)[-1]  # noqa: E731
recent = {name(p): (p, pos) for p, pos in ((thor, 900.0), (hulk, 1200.0), (net, 1500.0), (fresh, 800.0))}


def start(lib):
    """The app's start: a new watcher; one poll, as gui._watch_players does it."""
    w = LL.PlayerWatcher(lambda n: None, None, windows=lambda: [], recent=lambda: recent,
                         vlc_seen=lib.vlc_start(recent))
    return w, poll(lib, w)


def poll(lib, w):
    ev = w.poll()
    for e in ev:
        if e["type"] == "progress":
            lib.local_progress_event(e["path"], e["position"], e["duration"], e["player"])
    lib.vlc_handled(w._last_vlc)
    return ev


old = LL.PlayerWatcher(lambda n: None, None, windows=lambda: [], recent=lambda: recent)
check("the bug: a watcher that remembers nothing replays VLC's whole list", len(old.poll()) == 4)

lib = Library(DATA, listener=L())
for p, pos in ((thor, 900.0), (hulk, 1200.0), (net, 1500.0), (fresh, 3000.0)):
    lib.local_progress[ppath(p)] = {"pos": pos, "dur": 6000.0, "watched": False, "updated": 1, "player": "VLC"}
lib.watch_log.add("movie", "Thor", source="Video Capture player")
lib.watch_log.add("movie", "Ghosted", source="Netflix")
lib.watch_log.add("movie", "Iron Man", source="Video Capture player")
_, ev = start(lib)
st = lambda p: lib.local_progress[ppath(p)]["watched"]  # noqa: E731
check("first start: nothing replayed", ev == [])
check("finished on this PC, flipped by VLC's old spot: restored", st(thor))
check("never finished: still in Continue watching", not st(hulk) and ppath(hulk) in lib.continue_watching())
check("finished on Netflix only: left alone", not st(net))
check("being watched again now (another spot): left alone", not st(fresh))
check("the restored one is off the list", ppath(thor) not in lib.continue_watching())

lib = Library(DATA, listener=L())     # killed and started again (an update)
w, ev = start(lib)
check("after an update: nothing replayed, still finished", ev == [] and st(thor))
recent[name(hulk)] = (hulk, 2400.0)
check("a new VLC position still counts", len(poll(lib, w)) == 1 and lib.local_progress[ppath(hulk)]["pos"] == 2400.0)
lib = Library(DATA, listener=L())
check("... and is saved at once", lib.local_progress[ppath(hulk)]["pos"] == 2400.0)
recent[name(hulk)] = (hulk, 3600.0)   # watched in VLC while the app was closed
_, ev = start(lib)
check("watched in VLC while the app was closed: noticed", len(ev) == 1)
finish()
