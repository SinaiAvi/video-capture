"""The screen's refresh rate (Hz): what it runs at, what it can do, switching it (Windows).

Windows lists only the modes the screen + cable + port can really do (a 4K 144 Hz monitor on HDMI 2.0 shows no
144), so "the best" = the highest rate it lists at the screen's current resolution.

  current(dev)       {w, h, hz} now
  rates(dev)         the rates it offers at that resolution, e.g. [60, 120]
  pick_for(fps, rs)  the rate a video plays most evenly at: an exact multiple of its frame rate (24 fps:
                     144 = 6x, 120 = 5x; 60 Hz shows 24 fps frames 3,2,3,2 times = judder), the highest one
  set_hz(dev, hz, keep)  switch (keep=False: until switched back / restart, nothing saved in Windows)

dev = QScreen.name() on Windows ("\\\\.\\DISPLAY1").
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

ENUM_CURRENT_SETTINGS = -1
ENUM_REGISTRY_SETTINGS = -2
DM_DISPLAYFREQUENCY = 0x00400000
CDS_UPDATEREGISTRY = 0x00000001
DISP_CHANGE_SUCCESSFUL = 0
DISP_MESSAGES = {1: "the PC has to restart for it", -1: "the screen driver refused it",
                 -2: "this screen can't do that rate", -3: "Windows couldn't save it", -4: "bad settings",
                 -5: "bad settings", -6: "bad settings"}


class DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
                ("dmFields", wintypes.DWORD), ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
                ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short),
                ("dmFormName", wintypes.WCHAR * 32), ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
                ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD), ("dmMediaType", wintypes.DWORD),
                ("dmDitherType", wintypes.DWORD), ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
                ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD)]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


def device_of_window(hwnd: int) -> str | None:
    """The Windows display device a window is (mostly) on, e.g. DISPLAY2; None = unknown."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        u = ctypes.windll.user32
        u.MonitorFromWindow.restype = wintypes.HMONITOR
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        mon = u.MonitorFromWindow(hwnd, 2)   # MONITOR_DEFAULTTONEAREST
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        return mi.szDevice if mon and u.GetMonitorInfoW(mon, ctypes.byref(mi)) else None
    except (OSError, AttributeError):
        return None


def _mode(dev: str | None, i: int) -> DEVMODEW | None:
    if sys.platform != "win32":
        return None
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    ok = ctypes.windll.user32.EnumDisplaySettingsW(dev or None, i, ctypes.byref(dm))
    return dm if ok else None


def current(dev: str | None) -> dict:
    dm = _mode(dev, ENUM_CURRENT_SETTINGS)
    if dm is None:
        return {}
    return {"w": dm.dmPelsWidth, "h": dm.dmPelsHeight, "hz": dm.dmDisplayFrequency, "bpp": dm.dmBitsPerPel}


def saved_hz(dev: str | None = None) -> int:
    """The rate saved in Windows (a switch for one video doesn't change it); 0 = unknown."""
    dm = _mode(dev, ENUM_REGISTRY_SETTINGS)
    return int(dm.dmDisplayFrequency) if dm else 0


def rates(dev: str | None) -> list[int]:
    """The refresh rates Windows offers at the screen's current resolution (low to high)."""
    cur = current(dev)
    if not cur:
        return []
    found, i = set(), 0
    while i < 2000:
        dm = _mode(dev, i)
        if dm is None:
            break
        if dm.dmPelsWidth == cur["w"] and dm.dmPelsHeight == cur["h"] and dm.dmDisplayFrequency > 1:
            found.add(int(dm.dmDisplayFrequency))
        i += 1
    found.add(int(cur["hz"]))
    return sorted(found)


def evenly(hz: int, fps: float) -> bool:
    """Does every video frame stay on screen the same number of refreshes? (119 Hz = 119.88, 59 = 59.94)"""
    if fps <= 1 or hz <= 1:
        return False
    k = round(hz / fps)
    return k >= 1 and abs(hz - k * fps) <= 1.1


def pick_for(fps: float, rs: list[int]) -> int | None:
    """The highest rate that shows this frame rate evenly, else the highest rate."""
    if not rs:
        return None
    even = [r for r in rs if evenly(r, fps)]
    return max(even) if even else max(rs)


def set_hz(dev: str | None, hz: int, keep: bool = False) -> tuple[bool, str]:
    """Switch the screen to hz at its current resolution. keep=True also saves it in Windows' settings."""
    dm = _mode(dev, ENUM_CURRENT_SETTINGS)
    if dm is None:
        return False, "only on Windows"
    if dm.dmDisplayFrequency == hz:
        return True, ""
    dm.dmDisplayFrequency = hz
    dm.dmFields = DM_DISPLAYFREQUENCY
    r = ctypes.windll.user32.ChangeDisplaySettingsExW(dev or None, ctypes.byref(dm), None,
                                                      CDS_UPDATEREGISTRY if keep else 0, None)
    return r == DISP_CHANGE_SUCCESSFUL, DISP_MESSAGES.get(r, f"error {r}")


def describe(dev: str | None, fps: float = 0.0) -> dict:
    """{hz, best, rates, even (video plays evenly now), pick (rate for this video), text}"""
    cur = current(dev)
    rs = rates(dev)
    hz, best = int(cur.get("hz") or 0), max(rs) if rs else 0
    pick = pick_for(fps, rs) if fps else None
    text = f"{hz} Hz" + (f" (can do {best} Hz)" if best > hz else " (its best)") if hz else "unknown"
    if fps and hz and not evenly(hz, fps):
        text += f" - {fps:.3g} fps doesn't fit {hz} Hz evenly (slight judder)"
    return {"hz": hz, "best": best, "rates": rs, "even": bool(fps and evenly(hz, fps)), "pick": pick,
            "text": text, "w": cur.get("w"), "h": cur.get("h")}
