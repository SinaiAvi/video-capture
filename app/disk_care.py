"""Disk care and power for the night runs (no window code except the Settings card at the bottom).

  free space   before auto-download fetches anything: the download drive must have at least `min_free_gb`
               (Settings, default 5 GB, 0 = don't check) - else nothing new is fetched and ONE warning is shown
               (again after 6 h at most).
  clean-up     downloaded episodes you've WATCHED, `cleanup_days` days after you watched them, go to the
               Recycle Bin (`cleanup_mode` "recycle") or into another folder (`cleanup_mode` "move",
               `cleanup_to`, keeping <show>\\Season NN). Default: off. Only files this app downloaded; never a file
               that isn't watched (AniList progress past it, or marked watched in a player), never one that is
               open in the player. Subtitle files next to it go with it. Recycle only on fixed local drives
               (elsewhere Windows would delete for good) - other drives are skipped.
  wake         Settings "Wake the PC at the schedule start": a Windows Task Scheduler task (`schtasks`, WakeToRun,
               daily at schedule_from) that runs "VideoCapture.exe --wake" (exits at once when the app runs).
               Created / removed only when the user saves Settings with it ticked / unticked.
  awake/sleep  while the line works inside the schedule the PC is kept awake (SetThreadExecutionState); when the
               PC was asleep before (the app's minute timer had a gap) and nobody has touched it since it woke,
               it is put to sleep again once nothing is left to do.
"""

import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from config import get as setting, in_schedule
from logs import log

SUB_EXT = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx")
TASK = "Video Capture - wake for downloads"
CLEAN_EVERY = 3600
WARN_EVERY = 6 * 3600
DEFAULTS = {"cleanup_mode": "off", "cleanup_days": 7, "cleanup_to": "", "min_free_gb": 5, "wake_pc": False}
NO_WINDOW = 0x08000000


def opt(settings: dict, key: str):
    v = settings.get(key)
    return DEFAULTS[key] if v is None else v


# ====================================================================== Windows helpers
def free_gb(folder: str) -> float | None:
    """Free space (GB) on the drive of folder (its first existing parent); None if unknown."""
    p = Path(folder or Path.home())
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return shutil.disk_usage(p).free / 1e9
    except OSError:
        return None


def fixed_drive(path: str) -> bool:
    """A local hard disk / SSD (has a Recycle Bin). Network / USB drives would delete for good."""
    try:
        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3   # DRIVE_FIXED
    except (AttributeError, OSError):
        return False


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]


def recycle(path: str) -> bool:
    """Send a file to the Recycle Bin (never a permanent delete). True when it is gone from its folder."""
    if not fixed_drive(path):
        return False
    op = _SHFILEOPSTRUCTW()
    op.wFunc = 3                                     # FO_DELETE
    op.pFrom = os.path.abspath(path) + "\0\0"
    op.fFlags = 0x40 | 0x10 | 0x04 | 0x400           # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    try:
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    except (AttributeError, OSError):
        return False
    return rc == 0 and not op.fAnyOperationsAborted and not os.path.exists(path)


def idle_seconds() -> float:
    """Seconds since the last keyboard / mouse input."""
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    try:
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
            return 0.0
        return ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000
    except (AttributeError, OSError):
        return 0.0


def keep_awake(on: bool):
    """Stop Windows from sleeping while on (the screen may still turn off)."""
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))
    except (AttributeError, OSError):
        pass


def go_to_sleep():
    try:
        ctypes.windll.powrprof.SetSuspendState(False, False, False)
    except (AttributeError, OSError):
        log.exception("couldn't put the PC to sleep")


# ====================================================================== wake timer (Task Scheduler)
def wake_command() -> tuple[str, str]:
    """(program, arguments) the wake task runs: this app with --wake (exits at once when it runs already)."""
    if getattr(sys, "frozen", False):
        return sys.executable, "--wake"
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    main = Path(__file__).with_name("main.py")
    return str(pyw if pyw.exists() else exe), f'"{main}" --wake'


def task_xml(at: str, command: str, args: str) -> str:
    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Video Capture: wakes the PC from sleep for the night downloads (Settings - Schedule).</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-01T{at}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <WakeToRun>true</WakeToRun>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author"><Exec><Command>{esc(command)}</Command><Arguments>{esc(args)}</Arguments></Exec></Actions>
</Task>
"""


def set_wake_task(on: bool, at: str = "01:00", run=subprocess.run, tmp_dir: Path | None = None) -> tuple[bool, str]:
    """Create (on) or remove the wake task. (ok, message)."""
    try:
        if not on:
            r = run(["schtasks", "/Delete", "/TN", TASK, "/F"], capture_output=True, text=True,
                    creationflags=NO_WINDOW)
            gone = r.returncode == 0 or "cannot find" in (r.stderr or "").lower()
            return gone, "The PC won't be woken any more." if gone else (r.stderr or r.stdout or "").strip()
        cmd, args = wake_command()
        folder = tmp_dir or Path(os.environ.get("TEMP") or Path.home())
        f = folder / "video-capture-wake-task.xml"
        f.write_text(task_xml(at, cmd, args), encoding="utf-16")
        try:
            r = run(["schtasks", "/Create", "/TN", TASK, "/XML", str(f), "/F"], capture_output=True, text=True,
                    creationflags=NO_WINDOW)
        finally:
            f.unlink(missing_ok=True)
        if r.returncode == 0:
            log.info("wake task set for %s", at)
            return True, (f"The PC will wake at {at} for the downloads (if Windows allows wake timers: Power "
                          "Options → Sleep → Allow wake timers).")
        return False, "Couldn't set the wake timer: " + (r.stderr or r.stdout or "").strip()
    except OSError as e:
        return False, f"Couldn't set the wake timer: {e}"


# ====================================================================== the helper the auto-downloader ticks
class DiskCare:
    def __init__(self, window, state_file: Path | None = None):
        self.w = window
        try:
            data_dir = Path(window.m.settings_file).parent
        except (AttributeError, TypeError):
            data_dir = Path(os.environ.get("TEMP") or ".")
        self.file = state_file or data_dir / "disk_care.json"
        try:
            self.seen: dict = json.loads(self.file.read_text(encoding="utf-8")).get("watched_seen", {})
        except (OSError, ValueError):
            self.seen = {}
        self.last_clean = 0.0
        self.last_warn = 0.0
        self.low = ""                   # "only 3.2 GB free on C:" while too little space
        self.recycle = recycle          # (tests replace these)
        self.sleep = go_to_sleep
        self.idle = idle_seconds
        self.awake = None               # what keep_awake was last set to
        self.last_tick = time.time()
        self.woke_at = 0.0              # the PC was asleep before this (the minute timer had a gap)
        self.idle_ticks = 0
        self.history: list[str] = []

    @property
    def s(self) -> dict:
        return self.w.m.settings

    # ------------------------------------------------------------------ free space
    def folder(self) -> str:
        return self.s.get("folder") or str(Path.home() / "Downloads")

    def space_ok(self) -> bool:
        """Enough free space on the download drive for new episodes (warns once when not)."""
        try:
            need = float(opt(self.s, "min_free_gb") or 0)
        except (TypeError, ValueError):
            need = 0
        if need <= 0:
            self.low = ""
            return True
        free = free_gb(self.folder())
        if free is None or free >= need:
            self.low = ""
            return True
        drive = os.path.splitdrive(os.path.abspath(self.folder()))[0] or self.folder()
        self.low = f"only {free:.1f} GB free on {drive} (Settings: at least {need:g} GB)"
        if time.time() - self.last_warn > WARN_EVERY:
            self.last_warn = time.time()
            text = f"Auto-download skipped: {self.low}. Free some space (or let watched episodes be cleaned up " \
                   "in Settings)."
            log.warning(text)
            self.w.status(text)
            self.w.notify("Auto-download", text, True)
        return False

    # ------------------------------------------------------------------ watched files
    def _files(self) -> list[str]:
        """Files this app downloaded (finished downloads + aniplus downloads it remembers)."""
        out, seen = [], set()
        for it in self.w.m.items:
            p = (it.get("job") or {}).get("output")
            if it.get("job_state") == "done" and p:
                k = os.path.normcase(os.path.normpath(p))
                if k not in seen:
                    seen.add(k)
                    out.append(os.path.normpath(p))
        for k in getattr(self.w.lib, "file_ids", {}) or {}:
            if k not in seen:
                seen.add(k)
                out.append(k)
        return [p for p in out if os.path.isfile(p)]

    def _open_in_player(self) -> set[str]:
        out = set()
        for p in getattr(self.w, "players", None) or []:
            try:
                out.add(os.path.normcase(os.path.normpath(str(p.path))))
            except (AttributeError, RuntimeError):
                pass
        return out

    def watched_since(self, path: str, now: float | None = None) -> float | None:
        """When this file was (first known) watched; None = not watched."""
        from library import ppath
        now = now or time.time()
        lib = self.w.lib
        lp = lib.local_progress.get(ppath(path)) or next(
            (v for k, v in lib.local_progress.items() if os.path.normcase(k) == os.path.normcase(path)), {})
        if lp.get("watched"):
            return float(lp.get("updated") or self.seen.setdefault(os.path.normcase(path), now))
        if lp and lp.get("watched") is False and (lp.get("pos") or 0) > 0:
            return None   # being watched again / marked unwatched
        t = lib.file_target(path) if hasattr(lib, "file_target") else None
        if not t:
            return None
        e = lib.entries.get(t[0]) or {}
        if e.get("status") and (e.get("progress") or 0) >= t[1]:
            return float(self.seen.setdefault(os.path.normcase(path), now))   # AniList says watched: count from now
        return None

    def due(self, now: float | None = None) -> list[str]:
        """Watched files older than the setting (what a clean-up would touch)."""
        now = now or time.time()
        try:
            days = max(0.0, float(opt(self.s, "cleanup_days")))
        except (TypeError, ValueError):
            days = 7.0
        busy = self._open_in_player()
        out = []
        for p in self._files():
            if os.path.normcase(os.path.normpath(p)) in busy:
                continue
            since = self.watched_since(p, now)
            if since is not None and now - since >= days * 86400:
                out.append(p)
        self._save()
        return out

    def _save(self):
        try:
            self.file.write_text(json.dumps({"watched_seen": self.seen}), encoding="utf-8")
        except OSError:
            pass

    def companions(self, path: str) -> list[Path]:
        """Subtitle files that belong to the video (<name>.srt, <name>.he.srt, <name>.he.synced.srt…)."""
        v = Path(path)
        try:
            return [f for f in v.parent.iterdir() if f.is_file() and f.suffix.lower() in SUB_EXT
                    and (f.stem == v.stem or f.name.startswith(v.stem + "."))]
        except OSError:
            return []

    def clean(self, now: float | None = None) -> list[str]:
        """Recycle / move the watched files that are due. Returns one line per file handled."""
        mode = opt(self.s, "cleanup_mode")
        if mode not in ("recycle", "move"):
            return []
        dest = (self.s.get("cleanup_to") or "").strip()
        if mode == "move" and not dest:
            return []
        done = []
        for p in self.due(now):
            if mode == "recycle":
                if not self.recycle(p):
                    log.info("clean-up: couldn't send %s to the Recycle Bin (not a local disk?) - kept", p)
                    continue
                for c in self.companions(p):
                    self.recycle(str(c))
                self._forget(p, None)
                done.append(f"Recycle Bin: {Path(p).name}")
            else:
                target = self._move_target(p, dest)
                if os.path.normcase(str(target)) == os.path.normcase(p):
                    continue
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists():
                        continue
                    shutil.move(p, target)
                    for c in self.companions(p):
                        if not (target.parent / c.name.replace(Path(p).stem, target.stem, 1)).exists():
                            shutil.move(str(c), target.parent / c.name.replace(Path(p).stem, target.stem, 1))
                except OSError as e:
                    log.info("clean-up: couldn't move %s: %s", p, e)
                    continue
                self._forget(p, str(target))
                done.append(f"moved: {Path(p).name} → {target.parent}")
        if done:
            auto = getattr(self.w, "auto", None)
            for line in done:
                log.info("clean-up (watched episodes): %s", line)
                if auto is not None and hasattr(auto, "_record"):
                    auto._record("Clean-up", line, True)   # shown under Recent on the Auto-download page
            self.history = (done + self.history)[:60]
            what = "sent to the Recycle Bin" if mode == "recycle" else f"moved to {dest}"
            self.w.status(f"Clean-up: {len(done)} watched episode(s) {what}.")
            self.w.notify("Clean-up", f"{len(done)} watched episode(s) {what}.", False)
            try:
                self.w.m._save()
                self.w.lib.save()
            except Exception:
                log.exception("clean-up: saving")
        return done

    def _move_target(self, path: str, dest: str) -> Path:
        p = Path(path)
        try:
            rel = p.relative_to(Path(self.folder()))
        except ValueError:
            rel = Path(*p.parts[-3:]) if p.parent.name.lower().startswith("season") else Path(p.parent.name, p.name)
        return Path(dest) / rel

    def _forget(self, old: str, new: str | None):
        """The file moved (new) or went to the Recycle Bin (None): keep the app's records right."""
        from library import _fkey, ppath
        lib, k = self.w.lib, os.path.normcase(old)
        self.seen.pop(k, None)
        if new:
            if _fkey(old) in lib.file_ids:
                lib.file_ids[_fkey(new)] = lib.file_ids.pop(_fkey(old))
            for d in (lib.local_progress, lib.resume):
                if ppath(old) in d:
                    d[ppath(new)] = d.pop(ppath(old))
            for it in self.w.m.items:
                j = it.get("job") or {}
                if j.get("output") and os.path.normcase(os.path.normpath(j["output"])) == os.path.normcase(
                        os.path.normpath(old)):
                    j["output"] = new
        self._save()

    # ------------------------------------------------------------------ every minute (from auto-download)
    def tick(self, now: float | None = None):
        now = now or time.time()
        if now - self.last_tick > 300:      # the minute timer stood still: the PC was asleep
            self.woke_at = now
            self.idle_ticks = 0
            log.info("the PC woke up (%d min asleep)", (now - self.last_tick) // 60)
        self.last_tick = now
        if now - self.last_clean > CLEAN_EVERY and opt(self.s, "cleanup_mode") in ("recycle", "move"):
            self.last_clean = now
            self.clean(now)
        self.power(now)

    def power(self, now: float):
        """Keep the PC awake while the line works inside the schedule; sleep again after a wake-up for it."""
        if not opt(self.s, "wake_pc") or not setting(self.s, "schedule_enabled"):
            if self.awake:
                keep_awake(False)
                self.awake = False
            return
        auto = getattr(self.w, "auto", None)
        work = bool(getattr(self.w.m, "active", None)) or bool(auto and auto.busy())
        inside = in_schedule(self.s, datetime.fromtimestamp(now))
        want = work and inside
        if want != self.awake:
            keep_awake(want)
            self.awake = want
        self.idle_ticks = 0 if work else self.idle_ticks + 1
        # sleep again: woken for the night run (asleep before), nobody touched the PC since, 2 quiet minutes
        if (self.woke_at and inside and self.idle_ticks >= 2 and now - self.woke_at < 12 * 3600
                and self.idle() >= now - self.woke_at - 5 and not self._open_in_player()):
            log.info("the night run is done and nobody used the PC since it woke - back to sleep")
            self.woke_at = 0.0
            self.idle_ticks = 0
            self.sleep()


# ====================================================================== Settings card
def settings_card(dialog, settings: dict):
    """(card widget, save(settings) -> message) for the Settings dialog."""
    from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                                   QPushButton, QSpinBox, QVBoxLayout)
    card = QFrame()
    card.setObjectName("card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(8)

    def label(text, name=None, wrap=False):
        lb = QLabel(text)
        if name:
            lb.setObjectName(name)
        lb.setWordWrap(wrap)
        return lb
    lay.addWidget(label("Disk space and night runs", "sectionTitle"))

    row = QHBoxLayout()
    row.addWidget(label("Don't auto-download when the download drive has less than"))
    free = QSpinBox()
    free.setButtonSymbols(QSpinBox.NoButtons)
    free.setRange(0, 2000)
    free.setSuffix(" GB")
    free.setSpecialValueText("no limit")
    free.setValue(int(float(opt(settings, "min_free_gb") or 0)))
    row.addWidget(free)
    now_free = free_gb(settings.get("folder") or str(Path.home() / "Downloads"))
    row.addWidget(label(f"(free now: {now_free:.0f} GB)" if now_free is not None else "", "muted"))
    row.addStretch()
    lay.addLayout(row)

    row = QHBoxLayout()
    row.addWidget(label("Watched episodes I downloaded:"))
    mode = QComboBox()
    mode.addItems(["Keep them", "Send to the Recycle Bin", "Move to another folder"])
    mode.setCurrentIndex({"off": 0, "recycle": 1, "move": 2}.get(opt(settings, "cleanup_mode"), 0))
    row.addWidget(mode)
    row.addWidget(label("after"))
    days = QSpinBox()
    days.setButtonSymbols(QSpinBox.NoButtons)
    days.setRange(0, 365)
    days.setSuffix(" days")
    days.setValue(int(opt(settings, "cleanup_days")))
    row.addWidget(days)
    row.addStretch()
    lay.addLayout(row)
    row = QHBoxLayout()
    to = QLineEdit(settings.get("cleanup_to") or "")
    to.setPlaceholderText("folder to move them to (e.g. on another drive)")
    pick = QPushButton("Browse…")
    pick.clicked.connect(lambda: to.setText(QFileDialog.getExistingDirectory(dialog, "Move watched episodes to",
                                                                            to.text()) or to.text()))
    row.addWidget(to, 1)
    row.addWidget(pick)
    lay.addLayout(row)

    def mode_changed(k):
        to.setEnabled(k == 2)
        pick.setEnabled(k == 2)
        days.setEnabled(k != 0)
    mode.currentIndexChanged.connect(mode_changed)
    mode_changed(mode.currentIndex())
    lay.addWidget(label("Only episodes you've watched (AniList progress, or watched to the end in a player), counted "
                        "from when you watched them; files that aren't watched are never touched. Subtitle files "
                        "next to them go with them.", "muted", True))

    wake = QCheckBox("Wake the PC for the night run, let it sleep again after")
    wake.setToolTip("Wakes the PC from sleep at the schedule start, and lets it sleep again when the line is done")
    wake.setChecked(bool(opt(settings, "wake_pc")))
    wake.setToolTip("Adds a Windows Task Scheduler task “" + TASK + "” (removed when you untick this). The PC "
                    "goes back to sleep only if it was asleep before and nobody used it since it woke.")
    lay.addWidget(wake)
    lay.addWidget(label("Needs the schedule above. Windows must allow wake timers (Power Options → Sleep → Allow "
                        "wake timers); the PC must be asleep, not shut down.", "muted", True))

    def save(s: dict, run=subprocess.run) -> str:
        s["min_free_gb"] = int(free.value())
        s["cleanup_mode"] = ["off", "recycle", "move"][mode.currentIndex()]
        s["cleanup_days"] = int(days.value())
        s["cleanup_to"] = to.text().strip()
        msg = ""
        if s["cleanup_mode"] == "move" and not s["cleanup_to"]:
            s["cleanup_mode"] = "off"
            msg = "Clean-up is off: choose a folder to move watched episodes to."
        want = wake.isChecked() and bool(setting(s, "schedule_enabled"))
        at = setting(s, "schedule_from")
        have = s.get("wake_task_at") or ""
        s["wake_pc"] = wake.isChecked()
        if want and have != at:
            ok, m = set_wake_task(True, at, run)
            s["wake_task_at"] = at if ok else ""
            msg = m
        elif not want and have:
            ok, m = set_wake_task(False, run=run)
            if ok:
                s["wake_task_at"] = ""
            msg = m if wake.isChecked() is False else "No wake-up: switch on the schedule first."
        elif wake.isChecked() and not setting(s, "schedule_enabled"):
            msg = "No wake-up: switch on the schedule first."
        return msg
    return card, save
