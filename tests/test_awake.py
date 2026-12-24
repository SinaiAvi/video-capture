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
hwnd = u.CreateWindowExW(0, "STATIC", "t", 0x00CF0000, 10, 20, 300, 200, None, None, None, None)   # a hidden window
u.GetWindowLongW.restype = ctypes.c_long
style = lambda: u.GetWindowLongW(hwnd, -16) & 0xFFFFFFFF  # noqa: E731


def rect():
    r = wintypes.RECT()
    u.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


before = rect(), style()
saved = awake.fill_screen(hwnd)
check("fills the screen, with a border, no title bar", rect()[:2] == (0, 0) and rect()[2] >= 1000 and style() & awake.WS_BORDER
      and not style() & 0x00400000, (rect(), hex(style())))
awake.restore_window(hwnd, saved)
check("... and back as it was", rect() == before[0] and style() & ~0x10000000 == before[1] & ~0x10000000, (before, rect(), hex(style())))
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
import sharpen  # noqa: E402
check("full screen (1-px border, 3838x2158): 1080p fills it at exactly x2, 3840x2160",
      sharpen.fit_scale(3838, 2158, 1920, 1080) == 2.0 and sharpen.fit_scale(3838, 2158, 1280, 720) == 3.0)
check("a window much smaller still fits the whole picture", abs(sharpen.fit_scale(2000, 1000, 1920, 1080) - 1000 / 1080) < 1e-9)
w.close()
check("closed: released", not w._awake.on and w._awake._h is None)
finish()
