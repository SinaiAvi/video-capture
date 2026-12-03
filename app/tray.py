"""Windows notification-area (tray) icon with balloon notifications - no extra packages.

Runs its own hidden window + message loop on a background thread. Clicks are
delivered to the Tk thread through `events` (a queue polled by the app):
"show" (icon clicked / notification clicked), "exit", and "act:<name>" for the
other menu actions. The right-click menu is drawn from plain data the app hands over
with set_menu() (see tray_menu.py).
"""

import ctypes
import ctypes.wintypes as wt
import os
import queue
import sys
import threading

if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_USER, WM_CLOSE, WM_DESTROY, WM_COMMAND = 0x0400, 0x0010, 0x0002, 0x0111
WM_TRAY = WM_USER + 20
WM_SETTINGCHANGE, WM_DISPLAYCHANGE, WM_DPICHANGED = 0x001A, 0x007E, 0x02E0
WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP = 0x0202, 0x0203, 0x0205
NIN_BALLOONUSERCLICK = WM_USER + 5
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO, NIIF_ERROR, NIIF_USER, NIIF_NOSOUND, NIIF_LARGE_ICON = 0x1, 0x3, 0x4, 0x10, 0x20
TPM_RETURNCMD, TPM_RIGHTBUTTON = 0x0100, 0x0002
MF_STRING, MF_GRAYED, MF_POPUP, MF_SEPARATOR = 0, 0x1, 0x10, 0x800
IDI_APPLICATION = 32512
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
SM_CXSMICON, SM_CXICON = 49, 11
CMD_SHOW, CMD_EXIT = 1, 2
DEFAULT_MENU = [("default", "Open Video Capture", "show"), ("sep",), ("item", "Exit", "exit")]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


def _setup_prototypes():
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wt.ATOM
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPVOID]
    user32.LoadIconW.restype = wt.HICON
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.CreatePopupMenu.restype = wt.HMENU
    user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND,
                                      wt.LPVOID]
    user32.DestroyMenu.argtypes = [wt.HMENU]
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.DestroyWindow.argtypes = [wt.HWND]
    user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.LoadImageW.restype = wt.HANDLE
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowW.restype = wt.HWND
    user32.GetDpiForWindow.argtypes = [wt.HWND]
    user32.DestroyIcon.argtypes = [wt.HICON]
    user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
    user32.SetMenuDefaultItem.argtypes = [wt.HMENU, wt.UINT, wt.UINT]
    shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wt.BOOL
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE


def icon_size(metric: int = SM_CXSMICON) -> int:
    """The icon size at the taskbar's own scale. GetSystemMetrics says the scale from when Windows was signed in to
    (wrong after the scale or the main screen changes, e.g. to the TV)."""
    try:
        dpi = user32.GetDpiForWindow(user32.FindWindowW("Shell_TrayWnd", None))
        if dpi:
            return user32.GetSystemMetricsForDpi(metric, dpi)
    except (AttributeError, OSError):      # before Windows 10 1607
        pass
    return user32.GetSystemMetrics(metric)


def _menu_text(text: str) -> str:
    return str(text).replace("&", "&&").replace("\t", " ")[:200]


class TrayIcon:
    def __init__(self, tooltip: str = "Video Capture", icon_path: str = ""):
        self.tooltip = tooltip
        self.icon_path = icon_path        # .ico of the app's own symbol (else Windows' plain program icon)
        self.menu_data: list = DEFAULT_MENU
        self._big_icon = None
        self.events: "queue.Queue[str]" = queue.Queue()
        self.hwnd = None
        self.available = False
        if sys.platform != "win32" or os.environ.get("VC_NO_TRAY"):  # tests run without a tray icon
            return
        _setup_prototypes()
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), daemon=True)
        self._thread.start()
        ready.wait(5)

    # --- background thread ------------------------------------------------------
    def _run(self, ready: threading.Event):
        try:
            self._proc = WNDPROC(self._wndproc)  # keep a reference: ctypes callbacks must stay alive
            hinst = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.lpszClassName = "VideoCaptureTrayWindow"
            user32.RegisterClassW(ctypes.byref(wc))
            self.hwnd = user32.CreateWindowExW(0, wc.lpszClassName, "Video Capture tray", 0, 0, 0, 0, 0,
                                               None, None, hinst, None)
            self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            self._size = icon_size() or 16
            self._icon = self._load_icon(self._size)
            self._big_icon = self._load_icon(icon_size(SM_CXICON) or 32) if self.icon_path else None
            if not self._icon:
                self._icon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            nid.szTip = self.tooltip
            self.available = bool(self.hwnd) and bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        except Exception:
            self.available = False
        ready.set()
        if not self.available:
            return
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _load_icon(self, size: int):
        if not self.icon_path or not os.path.exists(self.icon_path):
            return None
        return user32.LoadImageW(None, self.icon_path, IMAGE_ICON, size, size, LR_LOADFROMFILE) or None

    def _rescale(self):
        """The taskbar's scale changed (another screen, another zoom): the icon in its new size."""
        size = icon_size() or 16
        new = self._load_icon(size) if size != self._size else None
        if new:
            old, self._icon, self._size = self._icon, new, size
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid(NIF_ICON)))
            user32.DestroyIcon(old)

    def _nid(self, flags: int) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icon
        return nid

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            event = lparam & 0xFFFF
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, NIN_BALLOONUSERCLICK):
                self.events.put("show")
            elif event == WM_RBUTTONUP:
                self._menu()
            return 0
        if msg in (WM_DISPLAYCHANGE, WM_SETTINGCHANGE, WM_DPICHANGED) and self.available:
            self._rescale()
        elif msg == getattr(self, "_taskbar_created", None) and self.available:   # Explorer started again
            self._rescale()
            nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            nid.szTip = self.tooltip
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        if msg == WM_CLOSE:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid(0)))
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _menu(self):
        actions: dict[int, str] = {}

        def fill(menu, entries):
            for e in entries:
                kind = e[0]
                if kind == "sep":
                    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                elif kind == "info":
                    user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, _menu_text(e[1]))
                elif kind == "sub":
                    sub = user32.CreatePopupMenu()
                    fill(sub, e[2])
                    user32.AppendMenuW(menu, MF_STRING | MF_POPUP, sub, _menu_text(e[1]))
                else:      # "item" / "default"
                    cid = 100 + len(actions)
                    actions[cid] = e[2]
                    user32.AppendMenuW(menu, MF_STRING, cid, _menu_text(e[1]))
                    if kind == "default":
                        user32.SetMenuDefaultItem(menu, cid, 0)

        menu = user32.CreatePopupMenu()
        try:
            fill(menu, self.menu_data or DEFAULT_MENU)
        except Exception:  # noqa: BLE001 - bad data: the plain menu
            user32.DestroyMenu(menu)
            menu, actions = user32.CreatePopupMenu(), {}
            fill(menu, DEFAULT_MENU)
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)  # lets the menu close when clicking elsewhere
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(menu)            # (destroys the sub-menus too)
        act = actions.get(cmd)
        if act in ("show", "exit"):
            self.events.put(act)
        elif act:
            self.events.put("act:" + act)

    # --- called from the app ------------------------------------------------------
    def notify(self, title: str, text: str, error: bool = False):
        """Windows notification (shown as a toast on Windows 10/11)."""
        if not self.available:
            return
        nid = self._nid(NIF_INFO)
        nid.szInfoTitle = title[:63]
        nid.szInfo = text[:255]
        if error or not self._big_icon:
            nid.dwInfoFlags = (NIIF_ERROR if error else NIIF_INFO) | NIIF_NOSOUND  # silent pop-up
        else:     # the app's own symbol in the notification
            nid.hBalloonIcon = self._big_icon
            nid.dwInfoFlags = NIIF_USER | NIIF_LARGE_ICON | NIIF_NOSOUND
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def set_menu(self, entries: list):
        """The right-click menu (plain data, see tray_menu.py); replaced whole, read by the tray thread."""
        self.menu_data = list(entries)

    def set_tooltip(self, text: str):
        if self.available:
            nid = self._nid(NIF_TIP)
            nid.szTip = text[:127]
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def close(self):
        if self.available and self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self.available = False
