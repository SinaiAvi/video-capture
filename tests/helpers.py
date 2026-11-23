"""Shared test tools: generated test videos, a configurable fake video site, result checks.

Nothing here touches your real captures/settings: every test works in tests/_work.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TESTS = Path(__file__).parent
APP = TESTS.parent / "app"
MEDIA = TESTS / "media"
WORK = TESTS / "_work"
sys.path.insert(0, str(APP))
os.environ["VC_NO_TRAY"] = "1"
# tests never use the real data folder (%LOCALAPPDATA%\\VideoCapture): an offscreen test run once
# cached icon images there without fonts, and the real app then showed empty boxes
os.environ["VC_DATA_DIR"] = str(WORK / "appdata")

import logs  # noqa: E402
from downloader import find_tool  # noqa: E402

logs.setup(WORK / "logs")  # test runs log to tests/_work/logs, not the console

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = ""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   ({detail})" if detail else ""), flush=True)
    if not ok:
        FAILS.append(name)


def finish():
    print(f"\n{'ALL PASSED' if not FAILS else f'{len(FAILS)} FAILED: ' + ', '.join(FAILS)}", flush=True)
    sys.exit(1 if FAILS else 0)


def fresh_dir(name: str) -> Path:
    d = WORK / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    return d


# ====================================================================== test videos
def ensure_media():
    """90-second test video (picture + 440 Hz tone) in every format the app handles."""
    if (MEDIA / "dash" / "manifest.mpd").exists():
        return
    ff = find_tool("ffmpeg")
    assert ff, "ffmpeg is needed for the tests"
    shutil.rmtree(MEDIA, ignore_errors=True)
    for d in ("enc", "sep/v", "sep/a", "sep/s", "dash"):
        (MEDIA / d).mkdir(parents=True)

    def run(*args):
        subprocess.run([ff, "-hide_banner", "-v", "error", "-y", *args], cwd=MEDIA, check=True)

    print("  generating test videos (one time)…", flush=True)
    run("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=90", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=90,aformat=channel_layouts=stereo", "-c:v", "libx264", "-preset", "ultrafast",
        "-b:v", "3M", "-g", "50", "-c:a", "aac", "-b:a", "128k", "-shortest", "src.mp4")
    # AES-128 encrypted TS HLS, two qualities
    (MEDIA / "enc" / "k.key").write_bytes(bytes(range(1, 17)))
    (MEDIA / "enc" / "keyinfo.txt").write_text(f"k.key\n{MEDIA / 'enc' / 'k.key'}\n00112233445566778899aabbccddeeff")
    run("-i", "src.mp4", "-c", "copy", "-hls_time", "4", "-hls_playlist_type", "vod", "-hls_key_info_file",
        str(MEDIA / "enc" / "keyinfo.txt"), "-hls_segment_filename", "enc/hi_%03d.ts", "enc/hi.m3u8")
    run("-i", "src.mp4", "-vf", "scale=640:360", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "800k", "-c:a",
        "copy", "-hls_time", "4", "-hls_playlist_type", "vod", "-hls_segment_filename", "enc/lo_%03d.ts", "enc/lo.m3u8")
    (MEDIA / "enc" / "master.m3u8").write_text(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,CODECS=\"avc1.42c01e,mp4a.40.2\"\nlo.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=3300000,RESOLUTION=1280x720,CODECS=\"avc1.64001f,mp4a.40.2\"\nhi.m3u8\n")
    # fMP4 video-only + separate audio + WebVTT subtitles
    run("-i", "src.mp4", "-map", "0:v", "-c", "copy", "-hls_time", "4", "-hls_playlist_type", "vod",
        "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", "sep/v/s%03d.m4s",
        "sep/v/index.m3u8")
    run("-i", "src.mp4", "-map", "0:a", "-c", "copy", "-hls_time", "4", "-hls_playlist_type", "vod",
        "-hls_segment_filename", "sep/a/s%03d.ts", "sep/a/index.m3u8")
    (MEDIA / "sep" / "s" / "sub.vtt").write_text("WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nשלום עולם\n\n"
                                                 "00:01:20.000 --> 00:01:25.000\nEnd line\n", encoding="utf-8")
    (MEDIA / "sep" / "s" / "index.m3u8").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:90\n#EXT-X-PLAYLIST-TYPE:VOD\n"
                                                    "#EXTINF:90.0,\nsub.vtt\n#EXT-X-ENDLIST\n")
    (MEDIA / "sep" / "master.m3u8").write_text(
        "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"English\",LANGUAGE=\"en\",DEFAULT=YES,CHANNELS=\"2\","
        "URI=\"a/index.m3u8\"\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"s\",NAME=\"עברית\",LANGUAGE=\"he\","
        "URI=\"s/index.m3u8\"\n#EXT-X-STREAM-INF:BANDWIDTH=3300000,RESOLUTION=1280x720,CODECS=\"avc1.64001f,mp4a.40.2\","
        "AUDIO=\"a\",SUBTITLES=\"s\"\nv/index.m3u8\n", encoding="utf-8")
    run("-i", "src.mp4", "-map", "0:v", "-map", "0:a", "-c", "copy", "-f", "dash", "-seg_duration", "4",
        "-use_timeline", "1", "-use_template", "1", "dash/manifest.mpd")


# ====================================================================== fake video site
class Site:
    """Serves tests/media over HTTP/1.1 with ranges. Options:
    rate: bytes/sec per connection (0 = full speed)
    faults: share of requests answered 503 or cut in the middle (deterministic)
    referer: required Referer header (403 otherwise)
    expire_after: {token: n} -> /tok/<token>/... answers 403 after n segment requests
    key_auth: /api/key/... needs 'Authorization: Bearer player-secret'; each link works once
    pages: {path: html bytes}
    """

    def __init__(self, port: int, rate=0, faults=0.0, referer=None, expire_after=None, key_auth=False, pages=None):
        import random
        self.rate, self.faults, self.referer = rate, faults, referer
        self.expire_after, self.key_auth, self.pages = dict(expire_after or {}), key_auth, pages or {}
        self.stats = {"requests": 0, "503": 0, "cut": 0, "max_conn": 0, "key_requests": [], "seg_by_token": {}}
        self._conn, self._lock, self._rnd, self._used_keys = 0, threading.Lock(), random.Random(7), set()
        site = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def setup(self):
                super().setup()
                with site._lock:
                    site._conn += 1
                    site.stats["max_conn"] = max(site.stats["max_conn"], site._conn)

            def finish(self):
                with site._lock:
                    site._conn -= 1
                try:
                    super().finish()
                except OSError:
                    pass

            def send(self, code, body=b"", ct="application/octet-stream", extra=()):
                self.send_response(code)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Authorization")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                try:
                    site._get(self)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{port}"

    def _get(self, h):
        path = h.path.split("?")[0]
        if path in self.pages:
            return h.send(200, self.pages[path], "text/html")
        if path.startswith("/api/key/"):
            ok = (not self.key_auth) or (h.headers.get("Authorization") == "Bearer player-secret"
                                         and path not in self._used_keys)
            self.stats["key_requests"].append((path, ok))
            if not ok:
                return h.send(401, b'{"error":"MISSING_AUTH"}', "application/json")
            self._used_keys.add(path)
            return h.send(200, (MEDIA / "enc" / "k.key").read_bytes())
        if path.startswith("/tok/"):
            _, _, token, rest = path.split("/", 3)
            limit = self.expire_after.get(token)
            used = self.stats["seg_by_token"].get(token, 0)
            if limit is not None and used >= limit:
                return h.send(403)
            if rest.endswith(".ts"):
                self.stats["seg_by_token"][token] = used + 1
            path = "/" + rest
        if self.referer and h.headers.get("Referer") != self.referer:
            return h.send(403)
        f = MEDIA / path.lstrip("/")
        if not f.is_file():
            return h.send(404)
        data = f.read_bytes()
        ct = {"m3u8": "application/vnd.apple.mpegurl", "mpd": "application/dash+xml", "ts": "video/mp2t",
              "mp4": "video/mp4"}.get(path.rsplit(".", 1)[-1], "application/octet-stream")
        if path.endswith("hi.m3u8") and self.key_auth:  # a new one-time key link on every playlist load
            data = f.read_text().replace('URI="k.key"', f'URI="/api/key/free/vid21/{time.time_ns()}"').encode()
        with self._lock:
            self.stats["requests"] += 1
            r = self._rnd.random()
        if r < self.faults / 2:
            self.stats["503"] += 1
            return h.send(503)
        start, end, code = 0, len(data) - 1, 200
        if h.headers.get("Range"):
            a, _, b = h.headers["Range"][6:].partition("-")
            start, end, code = int(a), int(b) if b else len(data) - 1, 206
        body = data[start:end + 1]
        h.send_response(code)
        h.send_header("Content-Type", ct)
        if code == 206:
            h.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        h.send_header("Content-Length", str(len(body)))
        h.send_header("Accept-Ranges", "bytes")
        h.end_headers()
        cut = len(body) // 2 if (self.faults / 2 <= r < self.faults and len(body) > 1000) else None
        if cut is not None:
            self.stats["cut"] += 1
        sent, t0 = 0, time.monotonic()
        while sent < len(body):
            if cut is not None and sent >= cut:
                h.close_connection = True
                h.connection.shutdown(2)
                return
            chunk = body[sent:sent + 65536]
            h.wfile.write(chunk)
            sent += len(chunk)
            if self.rate:
                ahead = sent / self.rate - (time.monotonic() - t0)
                if ahead > 0:
                    time.sleep(ahead)

    def close(self):
        self.httpd.shutdown()


# ====================================================================== app helpers
def post_capture(app_port: int, item: dict):
    urllib.request.urlopen(urllib.request.Request(
        f"http://127.0.0.1:{app_port}/capture", data=json.dumps(item).encode(),
        headers={"Origin": "chrome-extension://test", "Content-Type": "application/json"})).read()


def capture(app_port: int, url: str, title: str, page: str, kind: str = "hls", headers: dict | None = None,
            size: int = 0) -> dict:
    item = {"url": url, "kind": kind, "size": size, "pageUrl": page, "pageTitle": title,
            "time": time.time() * 1000, "headers": headers or {"Referer": page, "User-Agent": "test"}}
    post_capture(app_port, item)
    return item


class Recorder:
    """Manager listener that remembers popups and notifications."""

    def __init__(self):
        self.asked, self.notes, self.statuses = [], [], []

    def ask_download(self, item, already):
        self.asked.append((item, already))

    def notify(self, title, text, error):
        self.notes.append((title, text, error))

    def status(self, text):
        self.statuses.append(text)

    def item_changed(self, item):
        pass

    def item_removed(self, item):
        pass


def drive(m, until, timeout: float = 90, step: float = 0.1) -> bool:
    """Run the manager's loop until until() is true (or timeout)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        m.poll()
        if until():
            return True
        time.sleep(step)
    return False


def new_manager(name: str, port: int, settings: dict | None = None):
    from manager import Manager
    d = fresh_dir(name)
    (d / "settings.json").write_text(json.dumps({"notify": False, "folder": str(d / "out"), **(settings or {})}))
    rec = Recorder()
    m = Manager(port=port, data_file=d / "captures.json", settings_file=d / "settings.json",
                keys_file=d / "keys.json", listener=rec)
    m.start()
    return m, rec, d
