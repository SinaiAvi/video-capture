"""Wallpapers for a show: big pictures from wallhaven.cc (public API, safe-for-work only) + AniList's own art.

- PC = wide pictures (landscape), phone = tall ones (portrait); minimum size 4K (3840x2160 / 2160x3840) or 8K.
- Saved to  Pictures\\Video Capture Wallpapers\\<show>\\ ; on Windows one click sets the desktop wallpaper.
No Qt here; blocking calls (run them on a worker thread).
"""

import ctypes
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://wallhaven.cc/api/v1/search"
UA = "VideoCapture/1.3 (Anime Tracker; Windows)"
SIZES = {  # quality -> (PC minimum, phone minimum)
    "4k": ("3840x2160", "2160x3840"),
    "8k": ("7680x4320", "4320x7680"),
    "hd": ("1920x1080", "1080x1920"),
}


def _get(url: str, timeout: float = 25) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def search_url(query: str, kind: str = "pc", quality: str = "4k", page: int = 1) -> str:
    pc_min, phone_min = SIZES.get(quality, SIZES["4k"])
    params = {"q": query, "categories": "010",   # anime only
              "purity": "100",                     # safe for work only
              "atleast": pc_min if kind == "pc" else phone_min,
              "ratios": "landscape" if kind == "pc" else "portrait",
              "sorting": "relevance", "page": page}
    return API + "?" + urllib.parse.urlencode(params)


def parse_results(data: dict) -> list[dict]:
    out = []
    for x in data.get("data") or []:
        if x.get("purity") not in (None, "sfw"):
            continue
        w, _, h = (x.get("resolution") or "0x0").partition("x")
        th = x.get("thumbs") or {}
        out.append({"id": x.get("id"), "url": x.get("path"), "thumb": th.get("large") or th.get("original"),
                    "thumb_full": th.get("original") or th.get("large"),   # whole picture, not cropped
                    "width": int(w or 0), "height": int(h or 0),
                    "size": x.get("file_size") or 0, "page": x.get("url"), "source": "wallhaven"})
    return out


def search(query: str, kind: str = "pc", quality: str = "4k") -> list[dict]:
    """Biggest first. Tries the full name, then shorter forms ("Dr. Stone: Science Future" -> "Dr. Stone")."""
    seen, out = set(), []
    for q in query_forms(query):
        for r in parse_results(json.loads(_get(search_url(q, kind, quality)))):
            if r["id"] not in seen:
                seen.add(r["id"])
                out.append(r)
        if len(out) >= 12:
            break
    return sorted(out, key=lambda r: -(r["width"] * r["height"]))


def query_forms(name: str) -> list[str]:
    name = re.sub(r"\s+", " ", name or "").strip()
    forms = [name]
    short = re.split(r"\s*[:\-–(]\s*|\s+(?:season|part|cour)\b", name, flags=re.I)[0].strip()
    if short and short not in forms:
        forms.append(short)
    return [f for f in forms if len(f) >= 2]


def folder_for(show: str) -> Path:
    pics = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Pictures"
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", show).strip().rstrip(".") or "Anime"
    return pics / "Video Capture Wallpapers" / safe[:80]


def save(item: dict, show: str) -> Path:
    """Download the full picture (once) and return where it is."""
    folder = folder_for(show)
    folder.mkdir(parents=True, exist_ok=True)
    ext = os.path.splitext(urllib.parse.urlparse(item["url"]).path)[1] or ".jpg"
    path = folder / f"{item.get('source', 'img')}-{item.get('id') or abs(hash(item['url']))}{ext}"
    if not path.exists() or path.stat().st_size == 0:
        data = _get(item["url"], timeout=120)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return path


def set_desktop(path: Path) -> bool:
    """Windows desktop wallpaper (SPI_SETDESKWALLPAPER, saved + broadcast)."""
    try:
        return bool(ctypes.windll.user32.SystemParametersInfoW(20, 0, str(path), 3))
    except (AttributeError, OSError):
        return False
