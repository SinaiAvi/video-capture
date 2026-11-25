"""Player extras: mini player (picture-in-picture), chapter marks on the seek bar, sharpen picture (OpenGL).
Runs on the real screen (OpenGL needs it); the test video has no sound and the volume is 0 - silent."""
import subprocess
import time

from helpers import WORK, check, find_tool, finish, fresh_dir

D = fresh_dir("player_extras")
import os  # noqa: E402

os.environ["VC_DATA_DIR"] = str(D / "data")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from player import PlayerWindow  # noqa: E402

video = D / "Low Res S01E01.mp4"
subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=150",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an", str(video)], check=True)
SEGS = [{"type": "recap", "start": 0.0, "end": 20.0}, {"type": "intro", "start": 20.0, "end": 50.0},
        {"type": "credits", "start": 120.0, "end": 145.0}]
settings = {"player_volume": 0}


def pump(until, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if until():
            return True
        time.sleep(0.02)
    return False


def screen_shot(widget, name):
    widget.raise_()
    pump(lambda: False, 0.4)
    g = widget.mapToGlobal(QPoint(0, 0))
    app.primaryScreen().grabWindow(0, g.x(), g.y(), widget.width(), widget.height()).save(str(WORK / name))


w = PlayerWindow(str(video), "Low Res S01E01", settings=settings, segments_loader=lambda dur: SEGS,
                 memory_file=D / "data" / "player.json")
w.audio.setVolume(0)
w.audio.setMuted(True)
w.resize(1100, 650)
w.show()
check("video plays", pump(lambda: w.player.position() > 500))

# ---------------------------------------------------------------- chapter marks
check("segments loaded", pump(lambda: len(w.segments) == 3), str(w.segments))
spans = w.slider.segment_spans()
check("three chapter marks on the seek bar", len(spans) == 3 and all(b > a for _, a, b in spans), str(spans))
check("marks in time order and proportional", spans[0][1] < spans[1][1] < spans[2][1]
      and abs((spans[1][2] - spans[1][1]) - (spans[2][2] - spans[2][1]) * 30 / 25) < 6, str(spans))
w._hover_seek(30_000, w.slider.mapToGlobal(QPoint(spans[1][1] + 5, 5)))
check("hover names the chapter", "Intro" in w.preview_time.text(), w.preview_time.text())
w._hide_preview()
screen_shot(w, "player_chapters.png")

# ---------------------------------------------------------------- sharpen picture
w.sharp_action.setChecked(True)
check("sharpen: OpenGL viewport + frames drawn by the shader",
      pump(lambda: w.sharp is not None and w.sharp.frames > 20, 10),
      f"frames={w.sharp.frames if w.sharp else None} failed={w.sharp.failed if w.sharp else ''}")
check("sharpen: no GL error", w.sharp is not None and not w.sharp.failed, w.sharp.failed if w.sharp else "")
ms = w.sharp.average_ms() if w.sharp else 99
check("sharpen: frame copy + upload fits a 24 fps budget", ms < 14, f"{ms:.1f} ms per 720p frame")
check("setting remembered", settings.get("player_sharpen") is True)
pump(lambda: False, 3.5)   # the 3 s smoothness check must keep it on
check("sharpen: still on after the smoothness check", w.sharp is not None)
screen_shot(w, "player_sharpen.png")
w.sharp_action.setChecked(False)
check("sharpen off: normal picture again", w.sharp is None and w.video.isVisible()
      and type(w.view.viewport()).__name__ == "QWidget")
pos = w.player.position()
check("playback went on while switching", pump(lambda: w.player.position() > pos + 300, 5))

# ---------------------------------------------------------------- mini player
big = w.geometry()
w.enter_pip()
pump(lambda: False, 0.5)
flags = w.windowFlags()
check("mini player: frameless + always on top", bool(flags & Qt.FramelessWindowHint)
      and bool(flags & Qt.WindowStaysOnTopHint), str(flags))
check("mini player: small, controls hidden", w.width() <= 560 and not w.controls.isVisible(), f"{w.width()}x{w.height()}")
scr = w.screen().availableGeometry()
check("mini player: in the bottom-right corner", w.geometry().right() > scr.center().x()
      and w.geometry().bottom() > scr.center().y(), str(w.geometry()))
pos = w.player.position()
check("mini player: keeps playing", pump(lambda: w.player.position() > pos + 500, 5))
vp = w.view.viewport()
start = w.pos()


def mouse(kind, local, button=Qt.LeftButton):
    gl = vp.mapToGlobal(local)
    ev = QMouseEvent(kind, QPointF(local), QPointF(gl), button,
                     button if kind != QEvent.MouseButtonRelease else Qt.NoButton, Qt.NoModifier)
    w.eventFilter(vp, ev)


mouse(QEvent.MouseButtonPress, QPoint(50, 50))
mouse(QEvent.MouseMove, QPoint(10, 20))
mouse(QEvent.MouseButtonRelease, QPoint(10, 20))
check("mini player: dragged by the picture", w.pos() == start + QPoint(-40, -30), f"{start} -> {w.pos()}")
playing = w.player.playbackState()
mouse(QEvent.MouseButtonPress, QPoint(60, 60))
mouse(QEvent.MouseButtonRelease, QPoint(60, 60))
check("mini player: a click pauses", w.player.playbackState() != playing)
w.toggle()
w.pip_bar.show()
w.skip_btn.show()
w._place_overlays()
screen_shot(w, "player_pip.png")
w.sharp_action.setChecked(True)
check("sharpen works in the mini player too", pump(lambda: w.sharp is not None and w.sharp.frames > 5, 5))
w.sharp_action.setChecked(False)
w.exit_pip()
pump(lambda: False, 0.5)
check("back to full: frame + controls back", not (w.windowFlags() & Qt.FramelessWindowHint)
      and w.controls.isVisible(), str(w.windowFlags()))
check("back to full: same size as before", abs(w.width() - big.width()) < 4 and abs(w.height() - big.height()) < 4,
      f"{big} -> {w.geometry()}")
w.toggle_fullscreen()
pump(lambda: False, 0.3)
w.enter_pip()
pump(lambda: False, 0.3)
check("mini player from fullscreen", w._pip and not w.isFullScreen())
w.toggle_pip()
pump(lambda: False, 0.3)
w.close()
pump(lambda: False, 0.3)
finish()
