"""The screen stays on while a video plays (a Windows power request, cleared on pause / close), and the
fullscreen border that keeps menus on top of the live-upscale picture. Nothing shows on screen: the player
runs off-screen and the border is tried on a hidden window."""
import ctypes
import os
import subprocess
import time
from ctypes import wintypes

from helpers import check, find_tool, finish, fresh_dir

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
D = fresh_dir("awake")
os.environ["VC_DATA_DIR"] = str(D / "data")

import awake  # noqa: E402


def requests() -> str:
    """powercfg /requests needs admin rights; without them it can't be read (None)."""
    r = subprocess.run(["powercfg", "/requests"], capture_output=True, text=True, errors="replace")
    return r.stdout if r.returncode == 0 else None


a = awake.ScreenAwake("Video Capture test: playing")
check("on", a.set(True) and a.on)
seen = requests()
if seen is not None:
    check("Windows lists it", "Video Capture test: playing" in seen)
check("off", a.set(False) and not a.on)
seen = requests()
if seen is not None:
    check("... and it's gone", "Video Capture test: playing" not in seen)
check("on again, then closed", a.set(True) and (a.close() or True) and not a.on and a._h is None)

u = ctypes.windll.user32
u.CreateWindowExW.restype = wintypes.HWND
u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                              wintypes.HINSTANCE, ctypes.c_void_p]
hwnd = u.CreateWindowExW(0, "STATIC", "t", 0x80000000, 0, 0, 50, 50, None, None, None, None)   # WS_POPUP, hidden
u.GetWindowLongW.restype = ctypes.c_long
style = lambda: u.GetWindowLongW(hwnd, -16) & awake.WS_BORDER  # noqa: E731
awake.fullscreen_border(hwnd, True)
check("border on", bool(style()))
awake.fullscreen_border(hwnd, False)
check("border off", not style())
u.DestroyWindow(hwnd)

# the player: on while playing, off when paused and when closed
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from player import PlayerWindow  # noqa: E402

video = D / "Clip S01E01.mp4"
subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=20",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an", str(video)], check=True)
w = PlayerWindow(str(video), "Clip S01E01", settings={"player_volume": 0}, memory_file=D / "data" / "player.json")
w.audio.setMuted(True)


def pump(until, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if until():
            return True
        time.sleep(0.02)
    return False


w.player.play()
check("playing: screen kept on", pump(lambda: w._awake.on))
w.player.pause()
check("paused: Windows' own timer again", pump(lambda: not w._awake.on))
w.player.play()
pump(lambda: w._awake.on)
w.close()
check("closed: released", not w._awake.on and w._awake._h is None)
finish()
