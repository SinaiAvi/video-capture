"""Keep the screen on while a video plays (Windows power request: "powercfg /requests" lists it as
"Video Capture: playing a video"). Its own handle, so it never clashes with disk_care's keep-awake.

  ScreenAwake().set(True)   screen + PC stay on;  set(False) / close() = Windows' own timers again.

Also: fill_screen(hwnd) - menus and lists behind a fullscreen OpenGL window (Windows hands the
screen straight to it); the 1-px border Qt recommends (QWindowsWindowFunctions::setHasBorderInFullScreen)
keeps the normal desktop composition, so popups show on top."""
import ctypes
import sys
from ctypes import wintypes

DISPLAY_REQUIRED, SYSTEM_REQUIRED = 0, 1


class _Detailed(ctypes.Structure):
    _fields_ = [("module", wintypes.HMODULE), ("res_id", wintypes.ULONG), ("count", wintypes.ULONG),
                ("strings", ctypes.c_void_p)]


class _Reason(ctypes.Union):
    _fields_ = [("detailed", _Detailed), ("simple", wintypes.LPWSTR)]


class REASON_CONTEXT(ctypes.Structure):
    _fields_ = [("version", wintypes.ULONG), ("flags", wintypes.DWORD), ("reason", _Reason)]


class ScreenAwake:
    def __init__(self, reason: str = "Video Capture: playing a video"):
        self.on = False
        self._h = None
        self._reason = reason

    def _handle(self):
        if self._h is None and sys.platform == "win32":
            k = ctypes.windll.kernel32
            k.PowerCreateRequest.restype = wintypes.HANDLE
            k.PowerCreateRequest.argtypes = [ctypes.POINTER(REASON_CONTEXT)]
            ctx = REASON_CONTEXT(0, 1)                      # POWER_REQUEST_CONTEXT_SIMPLE_STRING
            ctx.reason.simple = self._reason
            h = k.PowerCreateRequest(ctypes.byref(ctx))
            self._h = h if h and h != wintypes.HANDLE(-1).value else 0
        return self._h

    def set(self, on: bool) -> bool:
        """True when Windows took it (or nothing changed)."""
        on = bool(on)
        if on == self.on:
            return True
        h = self._handle()
        if not h:
            return False
        k = ctypes.windll.kernel32
        fn = k.PowerSetRequest if on else k.PowerClearRequest
        fn.argtypes = [wintypes.HANDLE, ctypes.c_int]
        ok = all(fn(h, kind) for kind in (DISPLAY_REQUIRED, SYSTEM_REQUIRED))
        self.on = on
        return bool(ok)

    def close(self):
        self.set(False)
        if self._h:
            ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(self._h))
        self._h = None


GWL_STYLE, WS_BORDER, WS_POPUP = -16, 0x00800000, 0x80000000
FRAME = 0x00C00000 | 0x00040000 | 0x00080000 | 0x00020000 | 0x00010000 | 0x01000000
#       caption      resize edge  menu         minimize     maximize     maximized now
SWP_FRAME = 0x0004 | 0x0010 | 0x0020 | 0x0100              # NOZORDER|NOACTIVATE|FRAMECHANGED|NOCOPYBITS


class _Placement(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("min", wintypes.POINT), ("max", wintypes.POINT), ("normal", wintypes.RECT)]


class _Monitor(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("area", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def _user32():
    u = ctypes.WinDLL("user32")          # (own copy: other modules set other argtypes on ctypes.windll)
    u.GetWindowLongPtrW.restype = u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
    u.MonitorFromWindow.restype = wintypes.HMONITOR
    u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
    u.GetWindowPlacement.argtypes = u.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.c_void_p]
    return u


def fill_screen(hwnd: int) -> tuple | None:
    """The window covers its whole screen, with only a 1-px border. Returns what restore_window needs.

    Not Qt's showFullScreen: a live-upscaled (OpenGL) window that covers the screen WITHOUT a border is taken over by
    the graphics driver (menus behind the picture, a black screen / "no signal" when that starts or ends). Here the
    border is there in the same step, and never goes while the window is that big."""
    u = _user32()
    h = wintypes.HWND(hwnd)
    place, mon = _Placement(), _Monitor()
    place.length, mon.cbSize = ctypes.sizeof(place), ctypes.sizeof(mon)
    if not u.GetWindowPlacement(h, ctypes.byref(place)) or \
            not u.GetMonitorInfoW(u.MonitorFromWindow(h, 2), ctypes.byref(mon)):
        return None
    style = u.GetWindowLongPtrW(h, GWL_STYLE) & 0xFFFFFFFF
    u.SetWindowLongPtrW(h, GWL_STYLE, ctypes.c_int32((style & ~FRAME) | WS_POPUP | WS_BORDER).value)
    a = mon.area
    u.SetWindowPos(h, None, a.left, a.top, a.right - a.left, a.bottom - a.top, SWP_FRAME)
    return style, place


def restore_window(hwnd: int, saved: tuple):
    """Back to the window it was (size, place, maximized), in one step."""
    u = _user32()
    h, (style, place) = wintypes.HWND(hwnd), saved
    u.SetWindowLongPtrW(h, GWL_STYLE, ctypes.c_int32(style & ~0x01000000).value)    # (SetWindowPlacement maximizes it)
    u.SetWindowPlacement(h, ctypes.byref(place))
    u.SetWindowPos(h, None, 0, 0, 0, 0, SWP_FRAME | 0x0001 | 0x0002)
