"""Keep the screen on while a video plays (Windows power request: "powercfg /requests" lists it as
"Video Capture: playing a video"). Its own handle, so it never clashes with disk_care's keep-awake.

  ScreenAwake().set(True)   screen + PC stay on;  set(False) / close() = Windows' own timers again.

Also: fullscreen_border(hwnd) - menus and lists behind a fullscreen OpenGL window (Windows hands the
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


GWL_STYLE, WS_BORDER = -16, 0x00800000
SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020     # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED


def fullscreen_border(hwnd: int, on: bool = True) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    u = ctypes.windll.user32
    get = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
    put = getattr(u, "SetWindowLongPtrW", u.SetWindowLongW)
    get.restype = put.restype = ctypes.c_ssize_t
    get.argtypes = [wintypes.HWND, ctypes.c_int]
    put.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    style = get(hwnd, GWL_STYLE)
    new = (style | WS_BORDER) if on else (style & ~WS_BORDER)
    if new != style:
        put(hwnd, GWL_STYLE, new)
        u.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, SWP_FLAGS)
    return True
