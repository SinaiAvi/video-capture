"""Torrent downloads of titles that may be shared freely.

A magnet or link is looked up BEFORE anything connects to other people's computers, and only these go on:
  - films whose copyright ended, in the Internet Archive's curated collections (same rule as Find: find.py)
  - the Blender Foundation's free films (OPEN)
Everything else is refused, whatever the link's name says. What is downloaded is the source's own .torrent (its web
servers help the speed), never the pasted magnet. aria2 does the transfer; the rest (list, pause, merge, verify) is
the normal Download. No Qt here.
"""

from __future__ import annotations

import base64
import binascii
import glob
import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import jobs
from downloader import NO_WINDOW, Download, DownloadError
from find import ARCHIVE, ARCHIVE_LAST_YEAR, FindError, http_json
from http_engine import RATE, Stopped
from logs import log

VIDEO = (".mp4", ".mkv", ".m4v", ".avi", ".mpg", ".mpeg", ".mov", ".ogv", ".webm")
COLLECTIONS = {"feature_films", "silent_films", "prelinger", "classic_cartoons", "classic_tv"}   # not user uploads
OPEN = {"08ada5a7a6183aae1e09d831df6748d566095a10": ("Sintel (2010)", "sintel"),
        "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c": ("Big Buck Bunny (2008)", "big-buck-bunny"),
        "c9e15763f722f23e98a29decdfae341b98d53056": ("Cosmos Laundromat (2015)", "cosmos-laundromat"),
        "209c8226b299b308beaf2b9cd3fb49212dbd13ec": ("Tears of Steel (2012)", "tears-of-steel")}
MAX_TORRENT = 10 * 2**20
REFUSED = ("This isn't a title the app can confirm as free to share, so it wasn't downloaded. It takes public-domain "
           "films from the Internet Archive (archive.org) and the Blender Foundation's free films.")


class Refused(Exception):
    pass


def is_link(text: str) -> bool:
    t = text.strip().lower()
    return t.startswith(("magnet:", "http://", "https://"))


# ---------------------------------------------------------------------- .torrent files
def _decode(b: bytes, i: int = 0, depth: int = 0):
    """(value, next position) of one bencoded value."""
    if depth > 20:
        raise ValueError("too deep")
    c = b[i:i + 1]
    if c == b"i":
        e = b.index(b"e", i)
        return int(b[i + 1:e]), e + 1
    if c == b"l":
        out, i = [], i + 1
        while b[i:i + 1] != b"e":
            v, i = _decode(b, i, depth + 1)
            out.append(v)
        return out, i + 1
    if c == b"d":
        out, i = {}, i + 1
        while b[i:i + 1] != b"e":
            k, i = _decode(b, i, depth + 1)
            start = i
            v, i = _decode(b, i, depth + 1)
            out[k] = v
            if k == b"info" and depth == 0:
                out[b"hash"] = hashlib.sha1(b[start:i]).hexdigest()
        return out, i + 1
    e = b.index(b":", i)
    n = int(b[i:e])
    if n < 0 or e + 1 + n > len(b):
        raise ValueError("cut")
    return b[e + 1:e + 1 + n], e + 1 + n


def read_torrent(data: bytes) -> tuple[str, list[dict]]:
    """(hash, [{"index" (1...), "path", "size"}])."""
    d, _ = _decode(data)
    info = d[b"info"]
    text = lambda v: v.decode("utf-8", "replace")  # noqa: E731
    if b"files" not in info:
        return d[b"hash"], [{"index": 1, "path": text(info[b"name"]), "size": info[b"length"]}]
    return d[b"hash"], [{"index": i, "path": "/".join(text(p) for p in f[b"path"]), "size": f[b"length"]}
                        for i, f in enumerate(info[b"files"], 1)]


def pick_videos(files: list[dict]) -> list[dict]:
    """One file per film / episode: an mp4 or mkv if there is one (the Archive keeps several copies), the biggest."""
    best: dict[str, dict] = {}
    for f in files:
        stem, ext = os.path.splitext(f["path"])
        if ext.lower() not in VIDEO or "sample" in stem.lower():
            continue
        key = re.sub(r"(_512kb|_edit|\.ia|_archive)$", "", stem.lower())
        rank = (ext.lower() in (".mp4", ".mkv"), f["size"])
        if key not in best or rank > best[key]["rank"]:
            best[key] = {**f, "rank": rank}
    return [{k: v for k, v in f.items() if k != "rank"} for f in sorted(best.values(), key=lambda f: f["path"])]


# ---------------------------------------------------------------------- what may be downloaded
def magnet_hash(link: str) -> str:
    m = re.search(r"xt=urn:btih:([0-9a-z]+)", urllib.parse.unquote(link), re.I)
    h = m.group(1) if m else ""
    if len(h) == 32:
        try:
            return base64.b32decode(h.upper()).hex()
        except binascii.Error:
            return ""
    return h.lower() if re.fullmatch(r"[0-9a-fA-F]{40}", h) else ""


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read(MAX_TORRENT + 1)
    except (urllib.error.URLError, OSError) as e:
        raise FindError("no answer from " + urllib.parse.urlsplit(url).netloc) from e


def _year(meta: dict) -> int:
    for v in (meta.get("year"), meta.get("date"), meta.get("title")):
        m = re.search(r"\b(1[89]\d\d|20\d\d)\b", str(v or ""))
        if m:
            return int(m.group(1))
    return 0


def _archive(name: str, get) -> dict:
    """The Internet Archive's page `name`, when it's free to share."""
    d = get("https://archive.org/metadata/" + urllib.parse.quote(name, safe=""))
    meta = d.get("metadata") or {}
    col = meta.get("collection") or []
    col = {col} if isinstance(col, str) else set(col)
    year = _year(meta)
    if not (meta.get("mediatype") == "movies" and "publicdomain" in str(meta.get("licenseurl") or "").lower()
            and col & COLLECTIONS and 0 < year <= ARCHIVE_LAST_YEAR):
        raise Refused(REFUSED)
    t = next((f["name"] for f in d.get("files") or [] if str(f.get("name", "")).endswith("_archive.torrent")), "")
    if not t:
        raise Refused("The Internet Archive has no torrent for this film.")
    title = str(meta.get("title") or name)
    return {"title": title if str(year) in title else f"{title} ({year})",
            "page": "https://archive.org/details/" + urllib.parse.quote(name),
            "torrent": f"https://archive.org/download/{urllib.parse.quote(name)}/{urllib.parse.quote(t)}"}


def resolve(link: str, get=http_json, read=fetch) -> dict:
    """{"title", "page", "hash", "files", "torrent"} of a magnet / link, or Refused. Asks the internet: on a thread."""
    link, want = link.strip(), ""
    if link.lower().startswith("magnet:"):
        want = magnet_hash(link)
        if not want:
            raise Refused("This magnet link can't be read.")
    else:
        u = urllib.parse.urlsplit(link)
        host = (u.hostname or "").lower()
        m = re.match(r"/(?:details|download|embed)/([\w.-]+)", u.path)
        if host in ("archive.org", "www.archive.org") and m:
            src = _archive(m.group(1), get)
        elif host == "webtorrent.io" and u.path.startswith("/torrents/"):
            want = next((h for h, (_, n) in OPEN.items() if u.path == f"/torrents/{n}.torrent"), "")
        if not want and not (host in ("archive.org", "www.archive.org") and m):
            raise Refused(REFUSED)
    if want in OPEN:
        title, n = OPEN[want]
        src = {"title": title, "page": "https://webtorrent.io/free-torrents",
               "torrent": f"https://webtorrent.io/torrents/{n}.torrent"}
    elif want:
        q = urllib.parse.urlencode([("q", "btih:" + want), ("fl[]", "identifier"), ("rows", 1), ("output", "json")])
        r = get(f"{ARCHIVE}?{q}")
        if "response" not in r:      # (its search is down now and then: not the same as "not there")
            raise FindError("the Internet Archive's search doesn't answer now - try again soon")
        docs = r["response"].get("docs") or []
        if not docs:
            raise Refused(REFUSED)
        src = _archive(docs[0]["identifier"], get)
    try:
        data = read(src["torrent"])
        got, files = read_torrent(data)
    except (ValueError, KeyError, TypeError, IndexError) as e:
        raise FindError("the torrent file can't be read") from e
    if want and got != want:
        raise Refused("The source has a newer torrent of this film. Use its page instead: " + src["page"])
    videos = pick_videos(files)
    if not videos:
        raise Refused("There's no video in this torrent.")
    return {**src, "hash": got, "files": videos}


# ---------------------------------------------------------------------- the download list
def add(manager, src: dict) -> str:
    """Puts its videos in the download line (UI thread). Returns what happened, as a sentence."""
    n = 0
    for f in src["files"]:
        url = f"{src['torrent']}#{f['index']}"
        old = next((x for x in manager.items if x["url"] == url and x.get("job")), None)
        if old and (old["job_state"] in ("queued", "downloading") or
                    old["job_state"] == "done" and os.path.exists(old["job"]["output"])):
            continue
        if old:                                  # paused, failed or deleted since: again, from where it stopped
            manager.queue_download(old, old["job"])
            n += 1
            continue
        title = src["title"] if len(src["files"]) == 1 else Path(f["path"]).stem
        item = {"id": uuid.uuid4().hex, "kind": "torrent", "url": url, "pageUrl": src["page"], "pageTitle": title,
                "headers": {}, "time": time.time() * 1000, "size": f["size"], "hidden": None, "status": "Ready",
                "torrent": {"url": src["torrent"], "hash": src["hash"], **f},
                "info": {"role": "file", "duration": 0, "audio": [], "subs": [], "drm": False, "live": False,
                         "qualities": [{"label": "Torrent", "uri": url, "bandwidth": 0, "height": 0, "codecs": "",
                                        "audio": None}]}}
        job = jobs.make_job(item, manager.settings, name=title + ".mkv", start_now=True)
        if os.path.exists(job["output"]):        # another file of that name is never replaced
            job["output"] = str(Path(job["output"]).with_stem(f"{Path(job['output']).stem} {src['hash'][:6]}"))
        manager.items.append(item)
        manager.queue_download(item, job)
        n += 1
    if not n:
        return f"{src['title']} is already in the list."
    return f"Downloading {src['title']}" + (f" ({n} videos)" if n > 1 else "") + " on the PC."


# ---------------------------------------------------------------------- the transfer
def aria2() -> str | None:
    from paths import PROGRAM_DIR
    own = PROGRAM_DIR / "tools" / "aria2" / "aria2c.exe"
    if own.exists():
        return str(own)
    hits = glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages", "aria2*", "*",
                                  "aria2c.exe"))
    return shutil.which("aria2c") or (hits[-1] if hits else None)


_LINE = re.compile(r"\[#\w+ (\d+)B/(\d+)B.*?CN:(\d+)(?:.*?DL:(\d+)B)?")


class TorrentDownload(Download):
    """Like a direct file, only fetched by aria2 from as many places as it can find."""

    def command(self, exe: str, torrent: Path) -> list[str]:
        return [exe, f"--dir={self.parts}", f"--select-file={self.item['torrent']['index']}",
                # as many connections as there are: every peer, and 16 to each web server that has the file
                "--bt-max-peers=0", "--bt-request-peer-speed-limit=1000M", "--max-connection-per-server=16", "--split=64",
                "--min-split-size=1M", "--enable-dht=true", "--enable-peer-exchange=true", "--bt-enable-lpd=true",
                "--bt-tracker-connect-timeout=10", "--disk-cache=128M",
                "--seed-time=0", "--bt-remove-unselected-file=true", "--check-integrity=true", "--continue=true",
                "--auto-save-interval=5", "--file-allocation=none", "--follow-torrent=false",
                "--bt-stop-timeout=600", f"--max-overall-download-limit={int(RATE.rate)}",
                f"--stop-with-process={os.getpid()}", "--no-conf=true", "--human-readable=false",
                "--enable-color=false", "--summary-interval=1", "--console-log-level=error", "--download-result=hide",
                f"--torrent-file={torrent}"]

    def _file(self, http):
        exe, t = aria2(), self.item["torrent"]
        if not exe:
            raise DownloadError("aria2 is not installed (run: winget install aria2.aria2)")
        path = self.parts / "source.torrent"
        try:
            data = fetch(t["url"])
            if read_torrent(data)[0] != t["hash"]:
                raise DownloadError("the torrent changed at its source - add it again")
        except (FindError, ValueError, KeyError) as e:
            raise DownloadError(str(e)) from None
        path.write_bytes(data)
        pr = self.progress
        pr.total_bytes, pr.total_parts, pr.phase = t["size"], 1, "Downloading"
        p = subprocess.Popen(self.command(exe, path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, text=True, encoding="utf-8",
                             errors="replace")
        errors: list[str] = []

        def follow():
            for line in p.stdout:
                m = _LINE.search(line)
                if m:
                    pr.done_bytes = min(int(m.group(1)), t["size"])
                    pr.connections, pr.speed = int(m.group(3)), float(m.group(4) or 0)
                elif "rror" in line or "xception" in line:
                    errors.append(line.strip()[-200:])
        reader = threading.Thread(target=follow, daemon=True)
        reader.start()
        while p.poll() is None:
            if self.stop_event.wait(0.3):
                p.kill()
                p.wait()
                raise Stopped()
        reader.join(5)
        found = [f for f in self.parts.rglob("*") if f.is_file() and f.name == Path(t["path"]).name]
        if p.returncode or not found or found[0].stat().st_size != t["size"]:
            log.warning("aria2 ended with %s: %s", p.returncode, errors[-2:])
            raise DownloadError("nobody shares this film right now - try again later" if p.returncode == 7 else
                                "the torrent stopped: " + (errors[-1] if errors else f"code {p.returncode}"))
        pr.done_bytes, pr.done_parts, pr.speed, pr.connections = t["size"], 1, 0.0, 0
        return [{"args": [], "path": str(found[0]), "map": "va"}], 0.0
