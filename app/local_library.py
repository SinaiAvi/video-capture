"""Videos on this PC: library folders, release-name parsing, and following other players (VLC & co).

- scan(folders): every video file, with show / season / episode or movie title read from the file name
  ("Smallville.S01E04.1080p.BluRay..." -> Smallville S01E04, "Iron.Man.2.2010.1080p.BrRip" -> movie
  "Iron Man 2" (2010)).
- PlayerWatcher: every few seconds looks at the windows of known video players (VLC, MPC-HC/BE,
  PotPlayer, mpv, KMPlayer, Windows Media Player) to see which file is playing. A file counts as watched
  when it has been open for 90% of its length. VLC's own recent-files list gives full paths and the
  position where playback stopped. (A paused player still counts as watching - window titles can't tell.)
No Qt here.
"""

import ctypes
import ctypes.wintypes
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import naming

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".webm", ".ts", ".wmv", ".flv", ".mpg", ".mpeg", ".m2ts"}
QUALITY = re.compile(r"(?i)\b(2160p|1080p|720p|576p|480p|4k|uhd|hdr|hdr10|dv|bluray|blu-ray|brrip|bdrip|web-?dl|"
                     r"webrip|web|hdtv|dvdrip|remux|x264|x265|h\.?264|h\.?265|hevc|av1|aac|ac3|dts|ddp?5|atmos|"
                     r"yify|rarbg|nf|amzn|dsnp|hmax|proper|repack|extended|unrated|imax)\b")


def parse_release(name: str) -> dict:
    """{'title', 'year', 'series', 'season', 'episode'} from a file name."""
    stem = Path(name).stem if Path(name).suffix.lower() in VIDEO_EXT else name
    text = re.sub(r"[._]+", " ", stem)
    text = re.sub(r"\[[^\]]*\]", " ", text)          # [group] tags
    p = naming.parse_title(text)
    if not (p["series"] and p["episode"] is not None):
        fansub = re.match(r"^\s*(.+?)\s+-\s+(\d{1,4})(?:v\d)?(?:\s|\(|$)", text)  # "Show - 12 (1080p)"
        if fansub:
            p = {"series": fansub.group(1), "season": 1, "episode": int(fansub.group(2)), "title": text}
    if p["series"] and p["episode"] is not None:
        series = QUALITY.split(p["series"])[0]
        series = re.sub(r"\b(19|20)\d{2}\b\s*$", "", series).strip(" -–(")
        return {"title": f"{series} S{p['season']:02d}E{p['episode']:02d}", "year": None, "series": series,
                "season": p["season"], "episode": p["episode"]}
    m = re.search(r"\b(19[2-9]\d|20\d{2})\b", text)
    year = int(m.group(1)) if m else None
    title = text[:m.start()] if m and m.start() > 0 else QUALITY.split(text)[0]
    title = re.sub(r"\s+", " ", title).strip(" -–(")
    return {"title": title or stem, "year": year, "series": None, "season": None, "episode": None}


def scan(folders: list[str]) -> list[dict]:
    """[{path, name, size, mtime, title, year, series, season, episode}] for every video file."""
    out = []
    for folder in folders:
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".") and not d.endswith(".parts")
                       and d != "4K"]   # 4K copies (upscale.py) aren't a second copy of the episode
            for f in files:
                if Path(f).suffix.lower() not in VIDEO_EXT:
                    continue
                full = os.path.normpath(os.path.join(root, f))   # same spelling as downloads (positions)
                if len(full) > 1 and full[1] == ":":
                    full = full[0].upper() + full[1:]
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                if st.st_size < 20 * 1024 * 1024:  # skip samples / trailers
                    continue
                out.append({"path": full, "name": f, "size": st.st_size, "mtime": st.st_mtime, **parse_release(f)})
    return out


_durations: dict[str, float] = {}


def duration(path: str, ffprobe: str | None) -> float:
    """Length in seconds (ffprobe), cached."""
    if path in _durations:
        return _durations[path]
    d = 0.0
    if ffprobe and os.path.exists(path):
        try:
            r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                               capture_output=True, text=True, timeout=20, creationflags=0x08000000)
            d = float(r.stdout.strip() or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            d = 0.0
    _durations[path] = d
    return d


# ----------------------------------------------------------------------------- other players
PLAYERS = {  # process name -> (display name, how the window title ends)
    "vlc.exe": ("VLC", " - VLC media player"),
    "mpc-hc64.exe": ("MPC-HC", ""), "mpc-hc.exe": ("MPC-HC", ""),
    "mpc-be64.exe": ("MPC-BE", ""), "mpc-be.exe": ("MPC-BE", ""),
    "potplayermini64.exe": ("PotPlayer", " - PotPlayer"), "potplayermini.exe": ("PotPlayer", " - PotPlayer"),
    "mpv.exe": ("mpv", " - mpv"), "kmplayer.exe": ("KMPlayer", ""), "kmplayer64x.exe": ("KMPlayer", ""),
    "wmplayer.exe": ("Windows Media Player", " - Windows Media Player"),
}


def player_windows() -> list[tuple[str, str]]:
    """[(process exe name, window title)] of visible windows of known video players."""
    if sys.platform != "win32":
        return []
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    found = []

    def exe_of(hwnd) -> str:
        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
            return ""
        finally:
            kernel32.CloseHandle(h)

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                exe = exe_of(hwnd)
                if exe in PLAYERS:
                    found.append((exe, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found


def title_to_name(exe: str, title: str) -> str | None:
    """The file name a player shows in its window title, or None when nothing is playing."""
    suffix = PLAYERS[exe][1]
    if suffix and title.endswith(suffix):
        title = title[: -len(suffix)]
    elif suffix:
        return None  # e.g. "VLC media player" alone = nothing open
    title = title.strip()
    if not title or title.lower() in ("vlc media player", "media player classic home cinema", "potplayer", "mpv"):
        return None
    return title


def vlc_recent() -> dict[str, tuple[str, float]]:
    """VLC's recent files: {file name: (full path, last position in seconds)}."""
    ini = Path(os.environ.get("APPDATA", "")) / "vlc" / "vlc-qt-interface.ini"
    try:
        text = ini.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    sec = text.split("[RecentsMRL]", 1)
    if len(sec) < 2:
        return {}
    body = sec[1].split("\n[", 1)[0]
    lst = re.search(r"^list=(.*)$", body, re.M)
    times = re.search(r"^times=(.*)$", body, re.M)
    paths = [x.strip() for x in (lst.group(1) if lst else "").split(",") if x.strip()]
    ts = [x.strip() for x in (times.group(1) if times else "").split(",")]
    out = {}
    for i, mrl in enumerate(paths):
        if not mrl.startswith("file:///"):
            continue
        path = urllib.parse.unquote(mrl[8:]).replace("/", "\\")
        try:
            pos = int(ts[i]) / 1000 if i < len(ts) and ts[i].lstrip("-").isdigit() else 0.0
        except ValueError:
            pos = 0.0
        out[os.path.basename(path)] = (path, max(0.0, pos))
    return out


class PlayerWatcher:
    """Call poll() every few seconds. It returns events:
    {"type": "progress"|"watched", "player", "name", "path", "position", "duration"}."""

    WATCHED = 0.90

    def __init__(self, resolve, ffprobe: str | None, interval: float = 5.0, windows=player_windows,
                 recent=vlc_recent, clock=time.monotonic, vlc_seen: dict | None = None):
        self.resolve = resolve            # file name -> full path (library index) or None
        self.ffprobe = ffprobe
        self.interval = interval
        self.windows, self.recent, self.clock = windows, recent, clock
        self.seen: dict[tuple, dict] = {}  # (exe, name) -> {first, last, open_seconds, reported}
        self._last_vlc = dict(vlc_seen or {})   # (kept between runs: Library.vlc_start / vlc_handled)

    def poll(self) -> list[dict]:
        now = self.clock()
        events = []
        recent = self.recent()
        current = set()
        for exe, title in self.windows():
            name = title_to_name(exe, title)
            if not name:
                continue
            key = (exe, name)
            current.add(key)
            st = self.seen.setdefault(key, {"first": now, "last": now, "open": 0.0, "reported": False})
            gap = now - st["last"]
            st["open"] += min(gap, self.interval * 2)   # count time while the window stays open
            st["last"] = now
            path = (recent.get(name) or (None,))[0] or self.resolve(name)
            dur = duration(path, self.ffprobe) if path else 0.0
            pos = min(st["open"], dur) if dur else st["open"]
            events.append({"type": "progress", "player": PLAYERS[exe][0], "name": name, "path": path,
                           "position": pos, "duration": dur})
            if dur and not st["reported"] and st["open"] >= dur * self.WATCHED:
                st["reported"] = True
                events.append({"type": "watched", "player": PLAYERS[exe][0], "name": name, "path": path,
                               "position": pos, "duration": dur})
        for key in [k for k in self.seen if k not in current]:  # closed / switched to another file
            del self.seen[key]
        # VLC remembers where it stopped: use that position for "continue watching"
        for name, (path, pos) in recent.items():
            if pos and self._last_vlc.get(name) != pos:
                dur = duration(path, self.ffprobe)
                events.append({"type": "progress", "player": "VLC", "name": name, "path": path,
                               "position": pos, "duration": dur})
                if dur and pos >= dur * self.WATCHED:
                    events.append({"type": "watched", "player": "VLC", "name": name, "path": path,
                                   "position": pos, "duration": dur})
        self._last_vlc = {n: p for n, (_, p) in recent.items()}
        return events
