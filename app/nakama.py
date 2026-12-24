"""One Piece from onepiece-nakama.com (Hebrew subtitles burned into the picture), not from aniplus.

Each episode page (https://onepiece-nakama.com/episode/פרק-812/) has server buttons with a direct download link
in data-dl: "MEGA" / "MEGA 1" / "MEGA 2" (mega.nz/file/<id>#<key>) and "Google Drive"
(drive.google.com/uc?export=download&id=...). Which ones an episode has differs. Read straight from Python,
no browser: the page is plain HTML.

- Google Drive: a big file first gives a "can't scan for viruses" page; its form (confirm=t) gives the file,
  with byte ranges. Old files (2017-era ids) answer 404. A file downloaded by many people in a day can be blocked
  for ~24 h ("quota exceeded") - then the next server is used.
- MEGA: the file is encrypted (AES-128-CTR, key in the link after #). The API (g.api.mega.co.nz, a "g" request)
  gives a temporary download address and the size; pieces are fetched in parallel like any file, then decrypted.
  Free downloads have a transfer allowance per IP address (not published: about 5 GB per 6 hours, i.e. ~8-10
  episodes); when it's used up the server answers HTTP 509. Then MEGA is left alone (`mega_wait`): its episodes stay
  in the download list and go on by themselves (the manager's queue), asking again once an hour at most.

Google Drive is tried first (no per-PC allowance), then the MEGA servers.
"""
from __future__ import annotations

import base64
import html
import json
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import jobs
from downloader import Download, DownloadError
from http_engine import HttpError
from logs import log

SITE = "https://onepiece-nakama.com"
ANILIST_ID = 21                       # One Piece (the TV series, 1999-)
NAME = "וואן פיס"                      # its folder / file names: וואן פיס S01E813.mkv
UA = {"User-Agent": "Mozilla/5.0"}
EPISODE_URL = re.compile(r"^https?://(?:www\.)?onepiece-nakama\.com/episode/([^/?#]+)", re.I)
QUOTA_WORDS = ("quota", "too many users", "מכסת ההורדות")


class MegaLimit(DownloadError):
    """MEGA's free allowance is used up: not a failure - the download waits in the line."""


MEGA_PAUSE = 3600             # how long MEGA is left alone when it doesn't say when the allowance is back
_mega_until = 0.0


def mega_wait() -> float:
    """Seconds MEGA is still left alone (0 = it may be asked)."""
    return max(0.0, _mega_until - time.time())


def mega_until_text() -> str:
    return time.strftime("%H:%M", time.localtime(_mega_until))


def note_limit(headers=None) -> MegaLimit:
    """MEGA answered "allowance used up": leave it alone (X-MEGA-Time-Left = seconds until it's back, if sent)."""
    global _mega_until
    try:
        left = float((headers or {}).get("X-MEGA-Time-Left") or 0)
    except (TypeError, ValueError):
        left = 0
    if not mega_wait():
        _mega_until = time.time() + (min(max(left, 60), 6 * 3600) if left > 0 else MEGA_PAUSE)
        log.info("MEGA: free allowance used up - its downloads wait until %s", mega_until_text())
    return MegaLimit(MEGA_ERRORS[-17])


class NotOut(Exception):
    """No page for this episode (yet)."""


def handles(media_id) -> bool:
    try:
        return int(media_id) == ANILIST_ID
    except (TypeError, ValueError):
        return False


def page_url(episode: int) -> str:
    return f"{SITE}/episode/{urllib.parse.quote('פרק-' + str(int(episode))).lower()}/"


def episode_of(url: str) -> int | None:
    """812 for .../episode/פרק-812/ (encoded or not); None for anything else."""
    m = EPISODE_URL.match(url or "")
    if not m:
        return None
    n = re.search(r"(\d+)$", urllib.parse.unquote(m.group(1)))
    return int(n.group(1)) if n else None


def _get(url: str, data: bytes | None = None, headers: dict | None = None, timeout: int = 30):
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout)


# ---------------------------------------------------------------------- the episode page
def parse_servers(page: str, episode: int | None = None) -> list[dict]:
    """[{label, url, kind: mega|gdrive}] from an episode page, Google Drive first. Checks the page is that episode."""
    if episode is not None:
        m = re.search(r'data-opv-current[^>]*?data-number="(\d+)"', page, re.S)
        if m and int(m.group(1)) != int(episode):
            raise NotOut(f"the page is episode {m.group(1)}, not {episode}")
    out = []
    for tag in re.findall(r"<button\b[^>]*\bdata-dl=[^>]*>", page, re.S):
        dl = re.search(r'data-dl="([^"]+)"', tag)
        label = re.search(r'data-label="([^"]*)"', tag)
        if not dl:
            continue
        url = html.unescape(dl.group(1))
        kind = "mega" if "mega.nz/" in url else "gdrive" if "drive.google.com" in url else ""
        if kind and url not in [s["url"] for s in out]:
            out.append({"label": html.unescape(label.group(1)) if label else kind, "url": url, "kind": kind})
    return sorted(out, key=lambda s: s["kind"] != "gdrive")


def servers(episode: int) -> list[dict]:
    try:
        with _get(page_url(episode)) as r:
            page = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotOut(f"episode {episode} isn't on onepiece-nakama.com yet")
        raise
    found = parse_servers(page, episode)
    if not found:
        raise NotOut(f"episode {episode}'s page has no download servers")
    return found


# ---------------------------------------------------------------------- MEGA
def _b64(s: str) -> bytes:
    s = s.replace("-", "+").replace("_", "/")
    return base64.b64decode(s + "=" * (-len(s) % 4))


def mega_parts(link: str) -> tuple[str, bytes, bytes]:
    """(file handle, AES key, CTR start) of mega.nz/file/<handle>#<key> (or the old #!handle!key form)."""
    m = re.search(r"mega\.nz/(?:file|embed)/([\w-]+)#([\w-]+)", link) or re.search(r"mega\.nz/#!([\w-]+)!([\w-]+)", link)
    if not m:
        raise DownloadError(f"not a MEGA file link: {link[:60]}")
    k = struct.unpack(">8I", _b64(m.group(2))[:32])
    key = struct.pack(">4I", k[0] ^ k[4], k[1] ^ k[5], k[2] ^ k[6], k[3] ^ k[7])
    return m.group(1), key, struct.pack(">2I", k[4], k[5]) + b"\0" * 8


MEGA_ERRORS = {-2: "bad request", -9: "the file was deleted", -11: "access denied", -16: "the uploader's account is "
               "blocked", -17: "MEGA's free download allowance for this PC is used up (it refills within ~6 hours)",
               -18: "MEGA is busy - try again later"}


def mega_direct(link: str) -> dict:
    """{url, size, name, key, iv}: a temporary download address for a MEGA file (valid for hours)."""
    handle, key, iv = mega_parts(link)
    body = json.dumps([{"a": "g", "g": 1, "ssl": 0, "p": handle}]).encode()
    with _get(f"https://g.api.mega.co.nz/cs?id={int(time.time())}", body, {"Content-Type": "application/json"}) as r:
        ans = json.loads(r.read() or b"[]")
    d = ans[0] if isinstance(ans, list) and ans else ans
    if d == -17:
        raise note_limit()
    if isinstance(d, int):
        raise DownloadError("MEGA: " + MEGA_ERRORS.get(d, f"error {d}"))
    if not isinstance(d, dict) or not d.get("g"):
        raise DownloadError(f"MEGA: no download address ({str(d)[:80]})")
    name = ""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        attr = Cipher(algorithms.AES(key), modes.CBC(b"\0" * 16)).decryptor().update(_b64(d.get("at", "")))
        if attr.startswith(b"MEGA{"):
            name = json.loads(attr[4:].rstrip(b"\0").decode("utf-8", "replace")).get("n", "")
    except Exception:  # noqa: BLE001 - the name is only shown
        pass
    g = d["g"][0] if isinstance(d["g"], list) else d["g"]
    return {"url": g, "size": int(d.get("s") or 0), "name": name, "key": key, "iv": iv}


def decrypt(src: Path, dst: Path, key: bytes, iv: bytes, stop=None):
    """AES-128-CTR, the whole file from its start (~1 GB/s)."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    dec = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            if stop is not None and stop.is_set():
                from http_engine import Stopped
                raise Stopped()
            b = fi.read(16 * 1024 * 1024)
            if not b:
                break
            fo.write(dec.update(b))
        fo.write(dec.finalize())


# ---------------------------------------------------------------------- Google Drive
def drive_id(link: str) -> str | None:
    m = re.search(r"[?&]id=([\w-]+)", link) or re.search(r"/file/d/([\w-]+)", link)
    return m.group(1) if m else None


def drive_direct(link: str) -> dict:
    """{url, size, name}: Google Drive's own download address, past the "too large to scan" page."""
    fid = drive_id(link)
    if not fid:
        raise DownloadError("not a Google Drive file link")
    url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
    try:
        with _get(url, headers={"Range": "bytes=0-0"}) as r:
            ctype, rng = r.headers.get("Content-Type", ""), r.headers.get("Content-Range", "")
            disp = r.headers.get("Content-Disposition", "")
            head = r.read(4000) if "html" in ctype else b""
    except urllib.error.HTTPError as e:
        raise DownloadError("Google Drive: the file is gone (404)" if e.code == 404 else f"Google Drive: HTTP {e.code}")
    if "html" in ctype:
        text = head.decode("utf-8", "replace").lower()
        if any(w in text for w in QUOTA_WORDS):
            raise DownloadError("Google Drive: too many people downloaded this file today (try again in ~24 h)")
        raise DownloadError("Google Drive: a page instead of the video")
    m = re.search(r"/(\d+)$", rng)
    name = re.search(r'filename="([^"]+)"', disp)
    return {"url": url, "size": int(m.group(1)) if m else 0, "name": name.group(1) if name else ""}


# ---------------------------------------------------------------------- choosing + the download line
HEAD_BYTES = 4 * 1024 * 1024      # the start of a file: its header (resolution) is there in these MP4s


def pick(episode: int) -> tuple[dict, dict, list[str]]:
    """(server, its direct address, notes on the others). The servers of an episode don't always hold the same
    file (812: 1080p 534 MB on MEGA 1, 317 MB on MEGA 2; 1155: 674 MB on MEGA 2, 399 MB on the others), and the
    names don't always say: the start of each file is read and its real resolution taken. Highest resolution
    wins, then the biggest file (more detail); the same file on several servers: Google Drive (no per-PC
    allowance). Network: call off the GUI thread."""
    tried, ok = [], []
    for k, s in enumerate(servers(episode)):
        try:
            d = drive_direct(s["url"]) if s["kind"] == "gdrive" else mega_direct(s["url"])
            named = quality_of(d.get("name"))
            try:
                # (MEGA waiting for its allowance: chosen by the name and size it still gives, fetched later)
                d["height"] = 0 if s["kind"] == "mega" and mega_wait() else video_height(d)
            except MegaLimit:
                d["height"] = 0
            d["height"] = d["height"] or (int(named[:-1]) if named != "MP4" else 0)
            ok.append((s, d, k))
        except Exception as e:  # noqa: BLE001 - next server
            why = re.sub(r"^(MEGA|Google Drive): ", "", str(e))
            tried.append(f"{s['label']}: {why}")
            log.info("nakama: episode %s - %s didn't work: %s", episode, s["label"], e)
    if not ok:
        raise DownloadError("no server works right now (" + "; ".join(tried) + ")")
    top = max(d["height"] for _, d, _ in ok)
    for _, d, _ in ok:
        d["height"] = d["height"] or top     # unknown: as good as the others, then the size decides
    big = max(d["size"] for _, d, _ in ok if d["height"] == top) or 1
    # highest resolution; among those the biggest file - within 3% of it counts as the same file (then the
    # server order decides: Google Drive first)
    ok.sort(key=lambda x: (-x[1]["height"], 0 if x[1]["size"] >= big * 0.97 else 1 - x[1]["size"] / big, x[2]))
    s, d, _ = ok[0]
    others = [f"{o['label']}: {od['height'] or '?'}p {od['size'] // 1048576} MB" for o, od, _ in ok[1:]]
    log.info("nakama: episode %s - %s (%sp, %d MB)%s", episode, s["label"], d["height"] or "?",
             d["size"] // 1048576, f"; also: {', '.join(others)}" if others else "")
    return s, d, tried + others


def head_bytes(d: dict, n: int = HEAD_BYTES) -> bytes:
    """The first n bytes of a server's file, decrypted for MEGA. Raises on MEGA's used-up allowance (509)."""
    try:
        with _get(d["url"], headers={"Range": f"bytes=0-{n - 1}"}) as r:
            data = r.read(n)
    except urllib.error.HTTPError as e:
        if e.code == 509:
            raise note_limit(e.headers)
        raise DownloadError(f"HTTP {e.code}")
    if d.get("key"):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        data = Cipher(algorithms.AES(d["key"]), modes.CTR(d["iv"])).decryptor().update(data)
    return data


def video_height(d: dict) -> int:
    """The video's real height (1080, 720...) from the start of the file; 0 if its header isn't there."""
    import subprocess
    import tempfile
    from downloader import NO_WINDOW, find_tool
    data = head_bytes(d)
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "head.mp4"
        f.write_bytes(data)
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height",
                            "-of", "csv=p=0", str(f)], capture_output=True, text=True, timeout=30,
                           creationflags=NO_WINDOW)
    m = re.search(r"\d+", r.stdout or "")
    return int(m.group(0)) if m else 0


def quality_of(name: str) -> str:
    m = re.search(r"(\d{3,4})p", name or "")
    return f"{m.group(1)}p" if m else "MP4"


def add(manager, episode: int, server: dict, direct: dict, folder: str | None = None,
        start_now: bool = False) -> dict | None:
    """One Piece episode into the download line (UI thread). None if it is there already."""
    page = page_url(episode)
    url = server["url"] if server["kind"] == "mega" else direct["url"]
    for it in list(manager.items):
        if episode_of(it.get("pageUrl")) != episode or not it.get("job"):
            continue
        if it.get("job_state") in ("queued", "downloading", "paused"):
            return None
        if it.get("job_state") == "failed" and it.get("url") == url and hasattr(manager, "remove"):
            manager.remove([it])                       # same server again: goes on from its pieces
        elif it.get("job_state") == "failed" and hasattr(manager, "remove"):
            manager.remove([it], delete_pieces=True)   # another server: its pieces are of another file
    q = f"{direct['height']}p" if direct.get("height") else quality_of(direct.get("name"))
    item = {"id": uuid.uuid4().hex, "kind": "mega" if server["kind"] == "mega" else "file",
            "url": url,
            "pageUrl": page, "pageTitle": f"{NAME} פרק {episode}", "server": server["label"],
            "headers": {}, "time": time.time() * 1000, "size": direct.get("size") or 0, "hidden": None,
            "status": "Ready",
            "info": {"role": "file", "duration": 0, "audio": [], "subs": [], "drm": False, "live": False,
                     "qualities": [{"label": f"{q} · {server['label']}", "uri": server["url"], "bandwidth": 0,
                                    "height": int(q[:-1]) if q[:-1].isdigit() else 0, "codecs": "", "audio": None}]}}
    job = jobs.make_job(item, manager.settings, folder=folder, start_now=start_now)
    manager.items.append(item)
    manager.queue_download(item, job)
    return item


class MegaDownload(Download):
    """A MEGA file: a fresh address each run (they expire), pieces as usual, then decrypted."""

    def _file(self, http, url=None):
        if mega_wait():
            raise MegaLimit(MEGA_ERRORS[-17])
        try:
            d = mega_direct(self.item["url"])
            head_bytes(d, 1)                  # allowance used up: known before anything is prepared
        except OSError as e:
            raise DownloadError(f"MEGA not reachable: {e}")
        try:
            inputs, expected = super()._file(http, d["url"])
        except HttpError as e:
            if "HTTP 509" in str(e):          # ran out in the middle: goes on later from its pieces
                raise note_limit()
            raise
        enc = Path(inputs[0]["path"])
        plain = enc.with_name("source.mp4")
        self.progress.phase = "Decrypting"
        decrypt(enc, plain, d["key"], d["iv"], self.stop_event)
        return [{"args": [], "path": str(plain), "map": "all"}], expected
