"""Videos on this PC: release-name parsing, folder scan, following other players, progress & routing,
intro segments. Offline (fake players, fake AniList/Trakt). Runs in tests/_work."""
import os
import shutil
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from helpers import WORK, check, finish  # noqa: E402

import intros  # noqa: E402
import local_library as L  # noqa: E402
from library import Library, show_key  # noqa: E402

DATA = WORK / "local"
shutil.rmtree(DATA, ignore_errors=True)
(DATA / "TV" / "Smallville").mkdir(parents=True)
(DATA / "Movies").mkdir(parents=True)


def big(path, mb=25):
    with open(path, "wb") as f:
        f.truncate(mb * 1024 * 1024)  # sparse: takes no real disk space
    return str(path)


print("\n--- release names")
cases = {
    "Iron.Man.2.2010.1080p.BrRip.x264.YIFY.mp4": ("Iron Man 2", None, None),
    "Smallville.S01E04.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRP.mkv": ("Smallville", 1, 4),
    "The Wrong Paris 2025 1080p NF WEB-DL DDP5 1 Atmos HDR AV1-Saon.mkv": ("The Wrong Paris", None, None),
    "[SubsPlease] Sousou no Frieren - 12 (1080p) [ABCD].mkv": ("Sousou no Frieren", 1, 12),
    "Game.of.Thrones.S02E03.720p.mkv": ("Game of Thrones", 2, 3),
}
for name, (title, season, ep) in cases.items():
    r = L.parse_release(name)
    got = (r["series"] or r["title"], r["season"], r["episode"])
    check(f"parse {name[:40]}", got == (title, season, ep), str(got))

print("\n--- folder scan")
e1 = big(DATA / "TV" / "Smallville" / "Smallville.S01E01.mkv")
e2 = big(DATA / "TV" / "Smallville" / "Smallville.S01E02.mkv")
mv = big(DATA / "Movies" / "Iron.Man.2.2010.1080p.mp4")
big(DATA / "Movies" / "sample.mkv", 1)  # too small: a sample
(DATA / "Movies" / "notes.txt").write_text("x")
files = L.scan([str(DATA)])
check("videos found, samples and other files skipped", sorted(os.path.basename(f["path"]) for f in files) ==
      ["Iron.Man.2.2010.1080p.mp4", "Smallville.S01E01.mkv", "Smallville.S01E02.mkv"])

print("\n--- following other players")
L._durations.update({e1: 2400.0, e2: 2400.0, mv: 7200.0})
clock = [0.0]
wins = [("vlc.exe", "Smallville.S01E01.mkv - VLC media player")]
recent = {}
w = L.PlayerWatcher(lambda n: {"Smallville.S01E01.mkv": e1}.get(n), None, interval=5, windows=lambda: wins,
                    recent=lambda: recent, clock=lambda: clock[0])
evs = []
for i in range(440):  # 440 polls x 5 s = 2200 s > 90% of 2400 s
    clock[0] += 5
    evs += w.poll()
watched = [e for e in evs if e["type"] == "watched"]
check("VLC file followed by window title", any(e["type"] == "progress" and e["path"] == e1 for e in evs))
check("watched once after 90% of its length", len(watched) == 1 and watched[0]["path"] == e1)
wins[:] = [("vlc.exe", "VLC media player")]
check("nothing open -> nothing reported", not [e for e in w.poll() if e["type"] == "watched"])
recent.update({"Iron.Man.2.2010.1080p.mp4": (mv, 3600.0)})
evs = w.poll()
check("VLC's saved position used for 'continue watching'",
      any(e["type"] == "progress" and e["path"] == mv and e["position"] == 3600 for e in evs))
check("other players: MPC title", L.title_to_name("mpc-hc64.exe", "Smallville.S01E02.mkv") == "Smallville.S01E02.mkv")
check("PotPlayer title", L.title_to_name("potplayermini64.exe", "x.mkv - PotPlayer") == "x.mkv")


class FakeTrakt:
    marks = []

    def __init__(self, *a, **k):
        pass

    def mark_episode(self, tid, s, e):
        FakeTrakt.marks.append((tid, s, e))

    def mark_movie(self, tid):
        FakeTrakt.marks.append((tid,))

    def watched_shows(self):
        return []

    def search(self, text, kinds="show,movie"):
        return []

    def watched_movies(self):
        return []

    def images(self, kind, tid):
        return {}


class Lst:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


print("\n--- progress & routing")
lib = Library(DATA / "data", listener=Lst(), trakt_client_id="x", trakt_factory=FakeTrakt) \
    if (DATA / "data").mkdir() is None else None
lib.trakt_token, lib.trakt_user = {"access_token": "t", "created_at": time.time(), "expires_in": 9e9}, {"name": "t"}
lib.trakt_map[show_key("Smallville", 1)] = {"kind": "show", "trakt": 77, "imdb": "tt0279600", "title": "Smallville"}
lib.local_files = files
lib.local_progress_event(e2, 900, 2400, "VLC")
check("continue watching lists started files", lib.continue_watching() == [e2])
msg = lib.local_watched(e1, 2400, "VLC")
t0 = time.time()
while time.time() - t0 < 3 and (77, 1, 1) not in FakeTrakt.marks:
    lib.poll()
    time.sleep(0.02)
check("watched file -> Trakt episode", (77, 1, 1) in FakeTrakt.marks, msg)
check("not reported twice", lib.local_watched(e1, 2400, "VLC") == "")
check("progress remembered", lib.progress_of(e1).get("watched") and lib.progress_of(e2)["pos"] == 900)
check("file found by name for other players", lib.resolve_name("Smallville.S01E02.mkv") == e2)
check("IMDb id known for intro times", lib.imdb_for("Smallville", 1) == "tt0279600")

print("\n--- intro segments")
segs = intros._scale([{"type": "intro", "start": 100, "end": 190, "length": 1420}], 1422)
check("small length difference shifts the times", segs[0]["start"] == 102)
segs = intros._scale([{"type": "intro", "start": 100, "end": 190, "length": 1420}], 1500)
check("large difference: times kept", segs[0]["start"] == 100)
check("segment at time", intros.at(segs, 150)["type"] == "intro" and intros.at(segs, 195) is None)

print("\n--- On this PC page")
from PySide6.QtWidgets import QApplication  # noqa: E402
app = QApplication.instance() or QApplication(sys.argv)
import gui  # noqa: E402
gdir = DATA / "gui"
gdir.mkdir()
win = gui.MainWindow(port=9679, data_file=gdir / "captures.json", settings_file=gdir / "settings.json",
                     keys_file=gdir / "keys.json")
win.lib.local_folders = [str(DATA)]
win.lib.local_files = files
win.lib.local_progress_event(e2, 900, 2400, "VLC")
win.show_page("library")
win.library_page.set_filter("LOCAL")
app.processEvents()
tops = [win.library_page.tree.topLevelItem(i).text(0) for i in range(win.library_page.tree.topLevelItemCount())]
check("continue watching, shows and movies listed", tops == ["Continue watching", "Smallville", "Movies (1)"], tops)
check("folder bar shown", not win.library_page.folder_bar.isHidden())

print("\n--- On this PC: playing and marking")
import library_page as LP  # noqa: E402
page = win.library_page
played = []
win.play_file = lambda path, mid=None, ep=None, url="", title="": played.append((path, mid, ep, title))
vis = {k for k, b in page.action_buttons.items() if not b.isHidden()}
check("local toolbar: Play, Play from start, Mark watched/unwatched, Open folder, Link show",
      vis == LP.VIEW_ACTIONS["local"], str(vis))
show = next(page.tree.topLevelItem(i) for i in range(page.tree.topLevelItemCount())
            if page.tree.topLevelItem(i).text(0) == "Smallville")
check("show groups start folded", not show.isExpanded())
show.setSelected(True)
page._update_actions()
check("show selected: Play targets its next unwatched episode",
      page.action_buttons["lplay"].isEnabled() and page.action_buttons["lplay"].text() == "Play S01E01",
      page.action_buttons["lplay"].text())
page.do("lplay")
check("Play on a show plays that episode", played and played[-1][0] == e1, str(played[-1:]))
show = next(r for r in page._all_rows() if r.data(0, LP.GROUP_ROLE) == "local|show|Smallville")
show.setExpanded(True)
ep1 = show.child(0)
page.tree.clearSelection()
ep1.setSelected(True)
page.tree.itemActivated.emit(ep1, 0)  # double-click / Enter
check("double-click / Enter on a video plays it", played[-1][0] == e1)
page.do("lstart")
check("Play from start forgets the position", played[-1][0] == e1 and not win.lib.resume.get(e1))
win.lib.trakt_token, win.lib.trakt_user = {"access_token": "t", "created_at": time.time(), "expires_in": 9e9}, {"name": "t"}
win.lib.trakt_factory = FakeTrakt
win.lib.trakt_map[show_key("Smallville", 1)] = {"kind": "show", "trakt": 78, "imdb": None, "title": "Smallville"}
page.tree.clearSelection()
sel = next(r for r in page._all_rows() if (r.data(0, LP.ACTION_ROLE) or [None, None])[1] == e1)
sel.setSelected(True)
page.do("lwatched")
t0 = time.time()
while time.time() - t0 < 3 and (78, 1, 1) not in FakeTrakt.marks:
    win.lib.poll()
    time.sleep(0.02)
check("Mark watched: file watched + sent to the linked Trakt show",
      win.lib.progress_of(e1).get("watched") and (78, 1, 1) in FakeTrakt.marks)
sel = next(r for r in page._all_rows() if (r.data(0, LP.ACTION_ROLE) or [None, None])[1] == e1)
check("show stays open after the refresh and the video stays selected", sel.parent().isExpanded() and sel.isSelected())
check("Mark unwatched offered for a watched video", page.action_buttons["lunwatched"].isEnabled())
page.do("lunwatched")
check("Mark unwatched", not win.lib.progress_of(e1).get("watched"))
check("show linked: shown in the list", win.lib.linked_to("Smallville", 1) == "Trakt: Smallville")
win.lib.local_progress[e2] = {"watched": True, "pos": 2400, "dur": 2400}
win.lib.trakt_map.pop(show_key("Smallville", 1))
win.lib.trakt_map[show_key("Smallville", 1)] = {"kind": "show", "trakt": 79, "imdb": None, "title": "Smallville"}
check("linking a show sends episodes already watched on this PC",
      win.lib.send_local_watched("Smallville", 1) == 1 and {"kind": "show", "trakt": 79, "season": 1, "episode": 2}
      in win.lib.trakt_pending + [m for m in [{"kind": "show", "trakt": t, "season": s, "episode": e}
                                               for t, s, e in FakeTrakt.marks]])
check("folded/open state remembered for the next start",
      win.lib.ui.get("fold", {}).get("local|show|Smallville") is True)
win.watcher.windows = lambda: []  # the real windows are not part of the test
win.close()

print("\n--- one spelling per file (folder scan 'C:/x\\y' vs downloads 'C:\\x\\y')")
import library as L  # noqa: E402
check("ppath: slashes and drive letter", L.ppath("c:/Users/x\\Videos/a.mkv") == "C:\\Users\\x\\Videos\\a.mkv")
prog, res = L._merge_paths(
    {"C:/V\\a.mkv": {"pos": 534, "updated": 20, "player": "Video Capture player"},
     "C:\\V\\a.mkv": {"pos": 11, "updated": 10, "player": "phone"}},
    {"C:/V\\a.mkv": 534, "C:\\V\\a.mkv": 11})
check("old duplicates merged, the newest stop wins", list(prog) == ["C:\\V\\a.mkv"] and prog["C:\\V\\a.mkv"]["pos"] == 534
      and res == {"C:\\V\\a.mkv": 534}, f"{prog} {res}")
lib.local_progress_event("C:/V\\b.mkv", 300, 1400, "VLC")
check("position saved from one page is found from the other",
      lib.progress_of("C:\\V\\b.mkv").get("pos") == 300 and lib.progress_of("c:/V/b.mkv").get("pos") == 300)
finish()
