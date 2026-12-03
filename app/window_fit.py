"""Every window of the app at most 2/3 of the screen, resizable from its edges, with minimize / maximize buttons.

One event filter on the QApplication sees each window the first time it is shown:
  - its size is cut to 2/3 of the screen's free area (width and height) and it is centred on that screen
    (dialogs on the screen of the window that opened them);
  - Windows: the window frame gets the resize border and the minimize + maximize ("full window") buttons, also
    for dialogs, which Qt shows without them.
Skipped: menus, tooltips, frameless windows (the mini player), message boxes, windows already full screen /
maximized (e.g. the next episode opened full screen) and windows that say so (property "vc_no_fit").
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget

MAX_PART = 2 / 3         # the user: "2/3 or less" (2026-11-28)
_SKIP_TYPES = (Qt.Popup, Qt.ToolTip, Qt.SplashScreen, Qt.Drawer, Qt.Sheet)


def max_size(screen) -> tuple[int, int]:
    a = screen.availableGeometry()
    return int(a.width() * MAX_PART), int(a.height() * MAX_PART)


def fit(w: QWidget, center: bool = True):
    """Cut the window to 2/3 of its screen and centre it (works for windows not shown yet too)."""
    parent = w.parentWidget().window() if w.parentWidget() is not None else None
    screen = (parent.screen() if parent is not None else None) or w.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        return
    mw, mh = max_size(screen)
    # an explicit minimum (setMinimumSize) bigger than 2/3 is lowered; a minimum that only comes from the
    # window's contents is left alone - it shrinks by itself when the contents adapt (wrapping bars, compact
    # banners), and the second fit (after the first resize) then gets the window down to 2/3
    lay = w.layout().minimumSize() if w.layout() is not None else None
    if w.minimumWidth() > mw and (lay is None or w.minimumWidth() > lay.width()):
        w.setMinimumWidth(mw)
    if w.minimumHeight() > mh and (lay is None or w.minimumHeight() > lay.height()):
        w.setMinimumHeight(mh)
    size = w.size()
    nw, nh = min(size.width(), mw), min(size.height(), mh)
    if (nw, nh) != (size.width(), size.height()):
        w.resize(nw, nh)
    if center:
        a = screen.availableGeometry()
        fg = w.frameGeometry()
        w.move(a.x() + (a.width() - fg.width()) // 2, a.y() + (a.height() - fg.height()) // 2)


def _frame_buttons(w: QWidget):
    """Windows: resize border + minimize/maximize buttons on the window frame (Qt leaves them off dialogs)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = int(w.winId())
        GWL_STYLE, WS_THICKFRAME, WS_MINIMIZEBOX, WS_MAXIMIZEBOX = -16, 0x00040000, 0x00020000, 0x00010000
        get = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        put = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get.restype = put.restype = ctypes.c_ssize_t
        get.argtypes = [ctypes.c_void_p, ctypes.c_int]
        put.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        style = get(hwnd, GWL_STYLE)
        new = style | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
        if new != style:
            put(hwnd, GWL_STYLE, new)
            # SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
            user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0004 | 0x0010 | 0x0020)
    except Exception:  # noqa: BLE001 - only looks
        pass


_class_icon = {"file": "", "done": set()}


def set_class_icon_file(path: str):
    _class_icon["file"] = path


def _set_class_icon(w: QWidget):
    """Qt gives its window classes Windows' plain program symbol; the taskbar shows that one whenever the app is
    too busy to answer "what's your icon?" (starting, a long job). The app's own symbol instead, once per class."""
    if sys.platform != "win32" or not _class_icon["file"] or QGuiApplication.platformName() != "windows":
        return
    try:
        import ctypes
        from ctypes import wintypes as wt
        u = ctypes.WinDLL("user32")               # (own copy: argtypes here don't touch other modules')
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetDpiForWindow.argtypes = [wt.HWND]
        u.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
        u.LoadImageW.restype = wt.HANDLE
        u.SetClassLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
        u.SetClassLongPtrW.restype = ctypes.c_void_p
        hwnd = int(w.winId())
        name = ctypes.create_unicode_buffer(200)
        u.GetClassNameW(hwnd, name, 200)
        if not name.value or name.value in _class_icon["done"]:
            return
        dpi = u.GetDpiForWindow(hwnd) or 96
        for index, metric in ((-14, 11), (-34, 49)):      # GCLP_HICON, GCLP_HICONSM <- SM_CXICON, SM_CXSMICON
            size = u.GetSystemMetricsForDpi(metric, dpi)
            icon = u.LoadImageW(None, _class_icon["file"], 1, size, size, 0x10)   # IMAGE_ICON, LR_LOADFROMFILE
            if icon:
                u.SetClassLongPtrW(hwnd, index, icon)
                _class_icon["done"].add(name.value)
    except Exception:  # noqa: BLE001 - only looks
        pass


def wants_fit(w: QWidget) -> bool:
    if not w.isWindow() or w.property("vc_fitted") or w.property("vc_no_fit"):
        return False
    if isinstance(w, QMessageBox):
        return False
    flags = w.windowFlags()
    if flags & Qt.FramelessWindowHint:
        return False
    if (flags & Qt.WindowType_Mask) in _SKIP_TYPES:
        return False
    return True


class WindowFitter(QObject):
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Show and isinstance(obj, QWidget) and obj.isWindow():
            _set_class_icon(obj)
        if ev.type() == QEvent.Show and isinstance(obj, QWidget) and wants_fit(obj):
            obj.setProperty("vc_fitted", True)
            if not (obj.windowState() & (Qt.WindowFullScreen | Qt.WindowMaximized)):
                center = isinstance(obj, QDialog) or obj.parentWidget() is None
                fit(obj, center=center)
                from PySide6.QtCore import QTimer
                from shiboken6 import isValid
                QTimer.singleShot(0, lambda o=obj, c=center: isValid(o) and not (o.windowState() & (
                    Qt.WindowFullScreen | Qt.WindowMaximized)) and fit(o, center=c))
            if not (obj.windowState() & Qt.WindowFullScreen):
                _frame_buttons(obj)
        return False


_fitter: WindowFitter | None = None


def install(app):
    global _fitter
    if _fitter is None:
        _fitter = WindowFitter(app)
        app.installEventFilter(_fitter)
    return _fitter
