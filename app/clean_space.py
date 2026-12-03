"""Clean space: which videos on this PC can go (watched ones first), how much each frees, and deleting them with their
4K copies and subtitles. Used by the PC's window (clean_dialog.py) and by the phone / TV (phone_link.py). No Qt here.

Only videos from scan() can be deleted: a phone sends their ids, never a path. What's playing or being made into 4K
now is left alone. Recycle Bin = can be put back (the space comes free when it's emptied); Windows would silently
delete a file that doesn't fit there, so those are refused instead.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import local_library
import upscale

SUBS = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx")


def _key(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _size(path) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _subs(path: str) -> list[str]:
    """Show S01E01.srt / .he.srt next to Show S01E01.mkv."""
    p = Path(path)
    start = p.stem.lower() + "."
    try:
        return [e.path for e in os.scandir(p.parent) if e.name.lower().startswith(start)
                and os.path.splitext(e.name)[1].lower() in SUBS]
    except OSError:
        return []


def _orphans(paths: list[str]) -> list[str]:
    """4K copies whose episode is gone (they take the most space and no list shows them)."""
    folders = set()
    for p in paths:
        folder = Path(p).parent
        folders.add(str(folder))
        up = folder.parent
        if up != folder and up.parent != up:         # the other seasons / shows next to it (not a whole drive)
            try:
                folders.update(e.path for e in os.scandir(up) if e.is_dir())
            except OSError:
                pass
    out = []
    tags = tuple(f" [{t}]" for t in upscale.ENGINE_TAG.values())
    for f in folders:
        try:
            for e in os.scandir(os.path.join(f, "4K")):
                stem, ext = os.path.splitext(e.name)
                if ext.lower() in local_library.VIDEO_EXT and stem.endswith(tags) and not upscale.original_of(e.path):
                    out.append(e.path)
        except OSError:
            pass
    return out


def in_use(window) -> set[str]:
    """Files playing in the app's player, or being made into 4K now."""
    out = set()
    for p in getattr(window, "players", None) or []:
        try:
            out.add(_key(p.src))
            o = upscale.original_of(str(p.src))
            if o:
                out.add(_key(o))
        except (RuntimeError, AttributeError):       # a closed player
            pass
    for j in getattr(upscale._jobs, "jobs", None) or []:
        if j.get("status") == "running":
            out.add(_key(j.get("src") or ""))
    return out


def scan(lib, items: list, busy: set = frozenset()) -> list[dict]:
    """[{id, path, show, label, media, watched, at, size, copies: {engine: bytes}, busy, orphan}] by show, episode."""
    from anilist import title_of
    from library import ppath
    paths = {_key(f["path"]): f["path"] for f in lib.local_files}
    for eps in lib.downloaded(items).values():
        for p in eps.values():
            paths.setdefault(_key(p), str(p))
    stems = {os.path.splitext(_key(p))[0]: v for p, v in lib.local_progress.items()}
    out = []
    known = list(paths.values())
    for path, orphan in [(p, False) for p in known] + [(p, True) for p in _orphans(known)]:
        if not os.path.isfile(path) or (not orphan and Path(path).parent.name == "4K"):
            continue
        name, stem = Path(path).name, _key(path)
        if orphan:                                   # ...\4K\Show S01E01 [4K Anime4K].mkv -> ...\Show S01E01
            tag = next(t for t in upscale.ENGINE_TAG.values() if Path(path).stem.endswith(f" [{t}]"))
            name = Path(path).stem[:-len(f" [{tag}]")] + Path(path).suffix
            stem = _key(Path(path).parent.parent / name)
        p = lib.local_progress.get(ppath(path)) or stems.get(os.path.splitext(stem)[0]) or {}
        info = local_library.parse_release(name)
        series, season, ep = info.get("series"), info.get("season"), info.get("episode")
        target = lib.file_target(path) if not orphan else lib.file_target(str(Path(path).parent.parent / name))
        show = series or "Movies"
        if target:
            show = title_of(lib.media_for(target[0]) or {}) or show
        watched = bool(p.get("watched"))
        if target and ((lib.entries.get(target[0]) or {}).get("progress") or 0) >= target[1]:
            watched = True
        label = f"S{season or 1:02d}E{ep:02d}" if series and ep is not None else \
            f"Episode {target[1]}" if target else info.get("title") or Path(name).stem
        out.append({"id": hashlib.sha1(_key(path).encode()).hexdigest()[:16], "path": path, "show": show,
                    "label": label + (" - 4K copy without its episode" if orphan else ""),
                    "media": target[0] if target else None, "watched": watched,
                    "at": p.get("updated") if p.get("watched") and p.get("updated") else os.path.getmtime(path),
                    "size": _size(path), "orphan": orphan, "busy": _key(path) in busy,
                    "copies": {} if orphan else {e: _size(c) for e, c in upscale.copies(path).items()}})
    return sorted(out, key=lambda x: (x["show"].lower(), x["label"]))


def total(x: dict, what: str = "all") -> int:
    """Bytes freed: what = "all" (the video and its 4K copies) or "copies" (only those)."""
    copies = sum(x["copies"].values())
    if what == "copies":
        return x["size"] if x["orphan"] else copies
    return x["size"] + copies


def pick(entries: list[dict], watched: bool = True, days: int = 0, keep: int = 0, now: float | None = None) -> list[dict]:
    """The list's filters: only watched ones, watched more than `days` ago, without the last `keep` watched of a show."""
    now = now or time.time()
    kept = set()
    if keep:
        shows: dict = {}
        for x in entries:
            if x["watched"] and not x["orphan"] and x["show"] != "Movies":
                shows.setdefault(x["show"], []).append(x)
        for xs in shows.values():
            kept |= {x["id"] for x in sorted(xs, key=lambda x: (x["at"], x["label"]))[-keep:]}
    return [x for x in entries if (x["watched"] or not watched) and x["id"] not in kept
            and (not days or now - x["at"] >= days * 86400)]


def enough(entries: list[dict], need: int, what: str = "all") -> list[dict]:
    """The longest-ago watched ones that together free `need` bytes."""
    out, got = [], 0
    for x in sorted((x for x in entries if x["watched"] and not x["busy"]), key=lambda x: x["at"]):
        if got >= need:
            break
        if total(x, what):
            out.append(x)
            got += total(x, what)
    return out


def drives(entries: list[dict]) -> list[dict]:
    """[{"drive": "C:", "free", "size"}] of the drives the videos are on."""
    out = []
    for d in sorted({os.path.splitdrive(os.path.abspath(x["path"]))[0].upper() for x in entries}):
        try:
            u = shutil.disk_usage(d + "\\")
            out.append({"drive": d, "free": u.free, "size": u.total})
        except OSError:
            pass
    return out


# ---------------------------------------------------------------------- deleting
def fits_recycle_bin(path: str) -> bool:
    """False: Windows would delete the file for good (USB / network drive, bin switched off, or bigger than the bin)."""
    if sys.platform != "win32":
        return False
    import winreg
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    k = ctypes.windll.kernel32
    if k.GetDriveTypeW(ctypes.c_wchar_p(root)) != 3:            # DRIVE_FIXED
        return False
    buf = ctypes.create_unicode_buffer(100)
    if not k.GetVolumeNameForVolumeMountPointW(ctypes.c_wchar_p(root), buf, 100):
        return False
    guid = buf.value[buf.value.find("{"):buf.value.find("}") + 1]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\"
                                                      "BitBucket\\Volume\\" + guid) as h:
            def val(name, default):
                try:
                    return winreg.QueryValueEx(h, name)[0]
                except OSError:
                    return default
            if val("NukeOnDelete", 0):
                return False
            cap = val("MaxCapacity", 0)                          # MB
    except OSError:
        cap = 0
    return not cap or _size(path) < cap * 2**20


def _remove(path: str, forever: bool) -> str:
    """"" when gone, else why not."""
    try:
        if not os.access(path, os.W_OK):
            os.chmod(path, stat.S_IWRITE)            # downloaded films are often read-only: Windows won't delete those
    except OSError:
        pass
    if forever:
        try:
            os.remove(path)
        except FileNotFoundError:
            return ""
        except OSError as e:
            return "open in another program" if getattr(e, "winerror", 0) == 32 else f"Windows refused: {e.strerror}"
        return ""
    if not fits_recycle_bin(path):
        return "doesn't fit in the Recycle Bin - choose Delete for good"
    import dup_scan
    return "Windows couldn't move it - it may be open in another program" if dup_scan.to_recycle_bin([path]) else ""


def delete(entries: list[dict], what: str = "all", forever: bool = False) -> dict:
    """{"deleted": count, "freed": bytes, "failed": [{"label", "why"}]}. Entries come from scan()."""
    done, freed, failed = 0, 0, []
    for x in entries:
        name = f"{x['show']} {x['label']}"
        if x["busy"]:
            failed.append({"label": name, "why": "playing or being made into 4K now"})
            continue
        if what == "copies":
            files = [x["path"]] if x["orphan"] else [str(p) for p in upscale.copies(x["path"]).values()]
        else:    # the video first: if it's in use, its copies and subtitles stay with it
            files = [x["path"]] + ([] if x["orphan"] else
                                   [str(p) for p in upscale.copies(x["path"]).values()] + _subs(x["path"]))
        why, n = "", 0
        for f in files:
            size = _size(f)
            why = _remove(f, forever)
            if why:
                break
            freed += size
            n += 1
        if why:
            failed.append({"label": name, "why": why})
        elif n:
            done += 1
    return {"deleted": done, "freed": freed, "failed": failed}


def forget(lib):
    """After deleting (UI thread): the files that are gone leave the lists; "watched" stays known."""
    lib.local_files = [f for f in lib.local_files if os.path.exists(f["path"])]
    for p in [p for p in lib.resume if not os.path.exists(p)]:
        lib.resume.pop(p, None)
    lib.save()
    lib.listener.library_changed()
