"""Chrome on demand: the app's browser work (auto-download pages, the nightly Netflix sync) is done by the Video Capture
extension inside the user's Chrome, with their own sign-ins. Chrome doesn't need to be open: when there is work and the
extension hasn't asked the app for any for a while, Chrome is started in the background (no window) with the profile
that has the extension; the extension then opens its own minimized windows. When the work is done and nobody uses
that Chrome (the extension reports no windows of the user's own), the app closes the Chrome IT started - never one
the user opened. No Qt here.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import winreg
from pathlib import Path

from logs import log

NO_WINDOW = 0x08000000
KEEPALIVE = "http://127.0.0.1:9614/keepalive"   # the app's own little page: keeps a Chrome it started running
#                                                (a Chrome started with no window quits at once); the extension
#                                                doesn't count its window as the user's
USER_DATA = Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"


def chrome_exe() -> str | None:
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
                p = winreg.QueryValue(k, None)
                if p and os.path.exists(p):
                    return p
        except OSError:
            continue
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              str(Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe")):
        if os.path.exists(p):
            return p
    return None


def extension_profile() -> str | None:
    """The Chrome profile folder ("Default", "Profile 4"...) where the Video Capture extension is loaded."""
    if not USER_DATA.is_dir():
        return None
    for prof in sorted(USER_DATA.iterdir()):
        sp = prof / "Secure Preferences"
        if not sp.is_file():
            continue
        try:
            settings = json.loads(sp.read_text(encoding="utf-8")).get("extensions", {}).get("settings", {})
        except (OSError, ValueError):
            continue
        for ext in settings.values():
            path = (ext or {}).get("path") or ""
            if not path or not os.path.isabs(path):
                continue
            try:
                man = json.loads((Path(path) / "manifest.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if man.get("name") == "Video Capture":
                return prof.name
    return None


def chrome_main_pids() -> list[int]:
    """Chrome's browser processes (not its renderers / helpers)."""
    try:
        out = subprocess.run(["wmic", "process", "where", "name='chrome.exe'", "get", "ProcessId,CommandLine",
                              "/format:csv"], capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    pids = []
    for line in out.splitlines():
        if "chrome.exe" in line.lower() and "--type=" not in line:
            try:
                pids.append(int(line.rsplit(",", 1)[1]))
            except (ValueError, IndexError):
                continue
    if not out:   # (wmic missing on newer Windows) - PowerShell
        try:
            ps = subprocess.run(["powershell", "-NoProfile", "-Command",
                                 "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                                 "? { $_.CommandLine -notmatch '--type=' } | % { $_.ProcessId }"],
                                capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout
            pids = [int(x) for x in ps.split() if x.isdigit()]
        except (OSError, subprocess.SubprocessError):
            pass
    return pids


def ours_running() -> bool:
    """A Chrome the app started is running: its browser process has the app's keep-alive page in its command line
    (so a restarted app still knows that Chrome is its own and closes it when done)."""
    try:
        ps = subprocess.run(["powershell", "-NoProfile", "-Command",
                             "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                             "? { $_.CommandLine -notmatch '--type=' -and $_.CommandLine -match '9614/keepalive' } | "
                             "% { $_.ProcessId }"],
                            capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout
        return any(x.isdigit() for x in ps.split())
    except Exception:  # noqa: BLE001 - unsure = not ours (never close a Chrome that may be the user's)
        return False


class ChromeKeeper:
    """started(): Chrome was started by the app (and wasn't running before) - only then may it close it."""

    START_AFTER = 75        # s without a word from the extension while there is work -> start Chrome
    RETRY = 180             # s between start attempts
    IDLE_CLOSE = 180        # s without work -> close the Chrome the app started (if nobody uses it)

    def __init__(self, enabled=lambda: True):
        self.enabled = enabled
        self.started_at = 0.0       # when the app started Chrome (0 = it didn't / not any more)
        self.tried_at = 0.0
        self.idle_since = 0.0
        self.closing_at = 0.0       # graceful close asked; firm close if still there 20 s later, still unused
        self.closing_pids: list[int] = []
        self.note = ""
        self._adopt_checked = False

    def tick(self, has_work: bool, extension_seen: float, user_windows: int | None, now: float | None = None):
        now = now or time.time()
        if not self.enabled():
            return
        if self.closing_at:
            if has_work or user_windows:          # needed / used again: leave it
                self.closing_at, self.closing_pids = 0.0, []
            elif now - self.closing_at > 20:
                alive = [p for p in chrome_main_pids() if p in self.closing_pids]
                if alive and user_windows == 0:
                    for pid in alive:
                        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                                       creationflags=NO_WINDOW)
                    log.info("Chrome: ended (no window, nothing open in it)")
                self.closing_at, self.closing_pids = 0.0, []
            return
        if has_work:
            self.idle_since = 0.0
            if now - extension_seen > self.START_AFTER and now - self.tried_at > self.RETRY:
                self.tried_at = now
                self.start()
            return
        if not self.started_at:
            if self._adopt_checked:
                return
            self._adopt_checked = True   # once: a Chrome an earlier run of the app started, still open
            if not ours_running():
                return
            self.started_at = now
            log.info("Chrome: one the app started earlier is still open - closed when not needed")
        self.idle_since = self.idle_since or now
        if now - self.idle_since < self.IDLE_CLOSE:
            return
        if user_windows:            # the user opened Chrome meanwhile: it's theirs now
            log.info("Chrome: started by the app, but in use now - left open")
            self.started_at = 0.0
            return
        if user_windows is None:    # the extension hasn't said (yet): wait
            return
        self.close(now)

    def start(self):
        exe, prof = chrome_exe(), extension_profile()
        if not exe or not prof:
            self.note = "Chrome or its profile with the Video Capture extension wasn't found"
            log.warning("Chrome: %s", self.note)
            return
        was_running = bool(chrome_main_pids())
        # not running: one minimized window with the app's page (keeps Chrome alive). Running: just make sure the
        # profile is loaded (the extension wakes with it) - no window opens in the user's Chrome.
        # A Chrome the app starts doesn't slow down covered / background windows: the small auto-download windows
        # keep playing (and the player's key arrives) even when other windows are over them.
        awake = ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                 "--disable-background-timer-throttling"]
        args = ["--no-startup-window"] if was_running else [*awake, "--start-minimized", "--new-window", KEEPALIVE]
        try:
            subprocess.Popen([exe, f"--profile-directory={prof}", *args], creationflags=NO_WINDOW, close_fds=True)
        except OSError as e:
            self.note = f"Chrome didn't start: {e}"
            log.warning("Chrome: %s", self.note)
            return
        if not was_running:
            self.started_at = time.time()
        self.note = "started in the background" if not was_running else "asked the open Chrome"
        log.info("Chrome: %s (profile %s) - work for the extension", self.note, prof)

    def close(self, now: float | None = None):
        """The Chrome the app started, with no window of the user's: close it gracefully (then leave it)."""
        pids = chrome_main_pids()
        self.started_at = 0.0
        for pid in pids:
            subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)
        self.closing_at, self.closing_pids = now or time.time(), pids
        log.info("Chrome: closing (started by the app for its work, done, not in use)")
