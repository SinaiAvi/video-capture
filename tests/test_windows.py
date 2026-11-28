"""Windows: at most 2/3 of the screen, resizable with min/max buttons; the player's next episode opens the way
the last one was (full screen) and its Skip / Next episode button doesn't move when the bar comes and goes."""
import subprocess
import time

from helpers import WORK, check, find_tool, finish, fresh_dir

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

app = QApplication([])

import window_fit  # noqa: E402

window_fit.install(app)
D = fresh_dir(WORK / "windows")


def pump(until, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.02)
    return False


print("\n--- window sizes")
scr = app.primaryScreen().availableGeometry()
mw, mh = int(scr.width() * 2 / 3), int(scr.height() * 2 / 3)
big = QDialog()
big.resize(4000, 3000)
big.setMinimumSize(3500, 100)
big.show()
pump(lambda: False, 0.3)
check("a too-big dialog is cut to 2/3 of the screen", big.width() <= mw and big.height() <= mh,
      f"{big.width()}x{big.height()} of {scr.width()}x{scr.height()}")
fg = big.frameGeometry()
check("... and centred on the screen", abs(fg.center().x() - scr.center().x()) < 40
      and abs(fg.center().y() - scr.center().y()) < 40, f"{fg.center()} vs {scr.center()}")
import ctypes  # noqa: E402

style = ctypes.windll.user32.GetWindowLongW(int(big.winId()), -16)
check("dialog has the resize border and minimize + maximize buttons",
      bool(style & 0x00040000) and bool(style & 0x00010000) and bool(style & 0x00020000), hex(style))
big.showMaximized()
check("full window works", pump(lambda: big.isMaximized(), 3))
small = QWidget()
small.resize(400, 300)
small.show()
pump(lambda: False, 0.2)
check("a small window keeps its size", (small.width(), small.height()) == (400, 300))
box = QMessageBox()
box.setText("x")
box.show()
pump(lambda: False, 0.2)
check("message boxes are left alone", not box.property("vc_fitted"))
pip = QWidget()
pip.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
pip.resize(4000, 3000)
pip.show()
pump(lambda: False, 0.2)
check("frameless windows (mini player) are left alone", not pip.property("vc_fitted"))
for x in (big, small, box, pip):
    x.close()

import gui  # noqa: E402

mwin = gui.MainWindow()
mwin.show()
pump(lambda: False, 0.5)
check("main window opens at 2/3 of the screen or less", mwin.width() <= mw + 2 and mwin.height() <= mh + 2,
      f"{mwin.width()}x{mwin.height()}")
for page in ("library", "home", "auto", "stats", "downloads"):
    mwin.show_page(page)
    pump(lambda: False, 0.1)
    mwin.resize(620, 420)
    pump(lambda: False, 0.2)
    check(f"main window can be made small on the {page} page (bars wrap, lists fit)",
          mwin.width() <= 640 and mwin.height() <= 440, f"{mwin.width()}x{mwin.height()}")
mwin.hide()
import show_page  # noqa: E402

sw = show_page.ShowWindow(mwin, 21)
sw.show()
pump(lambda: False, 0.5)
check("show page window at 2/3 or less", sw.width() <= mw + 2 and sw.height() <= mh + 2, f"{sw.width()}x{sw.height()}")
sw.resize(600, 420)
pump(lambda: False, 0.3)
check("show page can be made small (compact banner)", sw.height() <= 440 and sw._is_compact, f"{sw.width()}x{sw.height()}")
sw.close()

print("\n--- player: next episode in the same state")
ff = find_tool("ffmpeg")
clips = []
for n in (1, 2):
    p = D / f"Show S01E0{n}.mkv"
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=20:r=24", "-f", "lavfi", "-i",
                    "anullsrc=r=48000:cl=stereo", "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    str(p)], check=True, capture_output=True)
    clips.append(p)
from player import PlayerWindow  # noqa: E402

settings = {"player_volume": 0, "player_picture": "normal"}
opened = []


def next_one(state=None):
    w2 = PlayerWindow(str(clips[1]), "ep 2", settings=settings, memory_file=D / "mem.json")
    w2.take_state(state)
    opened.append((w2, state))


w = PlayerWindow(str(clips[0]), "ep 1", settings=settings, memory_file=D / "mem.json", on_next=next_one)
w.show()
pump(lambda: w.player.duration() > 0, 10)
w.audio.setMuted(True)
check("player window within 2/3 of the screen", w.width() <= mw and w.height() <= mh, f"{w.width()}x{w.height()}")
one_line = w.controls.height()
w.resize(480, 360)
pump(lambda: False, 0.5)
check("player can be made small: its buttons wrap onto more lines", w.width() <= 500 and w.controls.height() > one_line,
      f"{w.width()}x{w.height()}, bar {one_line} -> {w.controls.height()} px")
w.resize(900, 500)
pump(lambda: False, 0.3)
w.toggle_fullscreen()
pump(lambda: w.isFullScreen(), 3)
w.skip_btn.setText("Next episode ▶")
w.skip_btn.show()
w._show_controls()
w._place_overlays()
y_bar = w.skip_btn.y()
w._hide_controls()
w._place_overlays()
y_nobar = w.skip_btn.y()
check("Next episode button stays put when the bar hides / shows", y_bar == y_nobar, f"{y_bar} vs {y_nobar}")
check("... and it is above the bar", y_bar + w.skip_btn.height() <= w.height() - w.controls.sizeHint().height(),
      f"{y_bar + w.skip_btn.height()} / {w.height() - w.controls.sizeHint().height()}")
w.next_episode()
check("next episode opened", pump(lambda: bool(opened), 5))
w2, st = opened[0] if opened else (None, {})
check("it was handed 'full screen'", bool(st and st.get("fullscreen")), str({k: v for k, v in (st or {}).items()
                                                                           if k != "geometry"}))
check("the next episode plays full screen right away (no re-entering)", w2 is not None and pump(
    lambda: w2.isFullScreen(), 3))
from shiboken6 import isValid  # noqa: E402
check("the old window is gone", pump(lambda: not isValid(w) or not w.isVisible(), 3))
if w2:
    w2.exit_fullscreen()
    w2.close()
pump(lambda: False, 0.5)
finish()
