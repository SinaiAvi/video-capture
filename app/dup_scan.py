"""Duplicate videos on this PC: the same episode or movie saved twice (a re-download, a copy in another folder, an
older release). 4K copies (`<show>\\4K\\... [4K ...]`) are made on purpose and never count.

Same = the same AniList episode (files downloaded from aniplus know theirs), or the same show + season + episode
from the file name, or the same movie (title + year), or byte-identical (size + first / last MB) for the rest.
Each group suggests keeping the biggest file (usually the better release) and the rest go to the Recycle Bin
(Windows can put them back)."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import local_library


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def _quick_hash(path: str, size: int) -> str:
    h = hashlib.sha1(str(size).encode())
    try:
        with open(path, "rb") as f:
            h.update(f.read(1 << 20))
            if size > 2 << 20:
                f.seek(-(1 << 20), os.SEEK_END)
                h.update(f.read(1 << 20))
    except OSError:
        return ""
    return h.hexdigest()


def _is_4k_copy(path: str) -> bool:
    p = Path(path)
    return p.parent.name == "4K" and "[4K" in p.stem


def find(files: list[dict], file_episode=lambda p: None, title_of_id=lambda mid: "") -> list[dict]:
    """files: [{path, size, mtime, ...parse_release}] -> [{key, label, files: [{path, size, mtime, keep}]}],
    biggest groups first."""
    seen, groups = set(), {}
    for f in files:
        path = os.path.normcase(os.path.normpath(f["path"]))
        if path in seen or _is_4k_copy(f["path"]) or not os.path.exists(f["path"]):
            continue
        seen.add(path)
        info = {k: f.get(k) for k in ("title", "year", "series", "season", "episode")}
        if not info.get("title"):
            info.update(local_library.parse_release(Path(f["path"]).name))
        exact = file_episode(f["path"])
        if exact:
            key = ("anilist", int(exact[0]), int(exact[1]))
            label = f"{title_of_id(int(exact[0])) or info.get('series') or info['title']} - episode {exact[1]}"
        elif info.get("series") and info.get("episode") is not None:
            key = ("ep", _norm(info["series"]), info.get("season") or 1, int(info["episode"]))
            label = f"{info['series']} S{info.get('season') or 1:02d}E{int(info['episode']):02d}"
        elif info.get("year"):
            key = ("movie", _norm(info["title"]), info["year"])
            label = f"{info['title']} ({info['year']})"
        else:
            key = ("bytes", f.get("size") or 0)       # refined by content below
            label = info.get("title") or Path(f["path"]).stem
        groups.setdefault(key, {"key": key, "label": label, "files": []})["files"].append(
            {"path": f["path"], "size": f.get("size") or 0, "mtime": f.get("mtime") or 0})
    out = []
    for key, g in groups.items():
        if len(g["files"]) < 2:
            continue
        if key[0] == "bytes":       # only files that really are the same bytes
            by = {}
            for x in g["files"]:
                by.setdefault(_quick_hash(x["path"], x["size"]), []).append(x)
            for h, xs in by.items():
                if h and len(xs) > 1:
                    out.append({"key": ("bytes", h), "label": g["label"], "files": xs})
            continue
        out.append(g)
    for g in out:
        g["files"].sort(key=lambda x: (-x["size"], -x["mtime"]))
        for i, x in enumerate(g["files"]):
            x["keep"] = i == 0
    return sorted(out, key=lambda g: -sum(x["size"] for x in g["files"][1:]))


def to_recycle_bin(paths: list[str]) -> list[str]:
    """Moves files to the Recycle Bin (undo in Windows); returns the ones that couldn't be moved."""
    import ctypes
    from ctypes import wintypes as wt

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", wt.LPCWSTR), ("pTo", wt.LPCWSTR),
                    ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", wt.LPVOID),
                    ("lpszProgressTitle", wt.LPCWSTR)]
    FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT, FOF_NOERRORUI = 3, 0x40, 0x10, 0x4, 0x400
    failed = []
    for p in paths:
        op = SHFILEOPSTRUCTW(None, FO_DELETE, os.path.abspath(p) + "\0", None,
                             FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None)
        if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) != 0 or os.path.exists(p):
            failed.append(p)
    return failed
