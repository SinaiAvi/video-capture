"""Local HTTP server that receives captured media URLs from the browser extension.

Listens on 127.0.0.1 only (never reachable from the network). Requests are
accepted only from browser extensions: a normal web page cannot fake the
Origin header, so a malicious site cannot push URLs into the app.
"""

import json
import time
import os
import queue
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = int(os.environ.get("VC_PORT", "9614"))  # the extension talks to 9614; VC_PORT is for testing
MAX_BODY = 1024 * 1024  # 1 MB is far more than any capture needs
MAX_NETFLIX = 24 * 1024 * 1024   # a first Netflix sync: thousands of items per profile

ALLOWED_ORIGIN_PREFIXES = ("chrome-extension://", "moz-extension://", "extension://")
KINDS = {"file", "hls", "dash", "key"}  # "key" = AES key request (headers only, not shown)


def _origin_ok(origin: str | None) -> bool:
    # Extension service workers with host permissions may send no Origin at all;
    # web pages always send their own http(s) origin, which we reject.
    if not origin:
        return True
    return origin.startswith(ALLOWED_ORIGIN_PREFIXES)


def _clean(item: dict) -> dict | None:
    url = item.get("url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    kind = item.get("kind") if item.get("kind") in KINDS else "file"
    headers = item.get("headers") if isinstance(item.get("headers"), dict) else {}
    headers = {str(k): str(v) for k, v in headers.items()}
    size = item.get("size")
    key_hex = item.get("keyHex")
    return {
        "keyHex": key_hex if kind == "key" and isinstance(key_hex, str) and re.fullmatch(r"[0-9a-f]{32}", key_hex) else None,
        "url": url,
        "kind": kind,
        "contentType": str(item.get("contentType") or ""),
        "size": int(size) if isinstance(size, (int, float)) and size > 0 else 0,
        "method": "POST" if item.get("method") == "POST" else "GET",
        "headers": headers,
        "pageUrl": str(item.get("pageUrl") or ""),
        "pageTitle": str(item.get("pageTitle") or ""),
        "time": item.get("time") if isinstance(item.get("time"), (int, float)) else 0,
        "server": str(item.get("server") or "")[:40],   # aniplus server button that was clicked ("שרת 4")
    }


def _clean_event(path: str, item) -> dict | None:
    """/watched: {pageUrl, pageTitle, position, duration} from the extension (an episode played to the end).
    /anilist-auth: {url} - the AniList sign-in link, handed over by a second copy of the app."""
    if not isinstance(item, dict):
        return None
    if path == "/show":  # a second copy of the app was started: bring this window up instead
        return {"type": "show"}
    if path == "/anilist-auth":
        url = item.get("url")
        return {"type": "anilist-auth", "url": url} if isinstance(url, str) and url.startswith("animetracker://")             and len(url) < 4096 else None
    page = item.get("pageUrl")
    if not isinstance(page, str) or not page.startswith(("http://", "https://")):
        return None
    if path == "/auto-done":   # the extension finished trying the servers of an auto-download page
        tried = item.get("tried") if isinstance(item.get("tried"), list) else []
        return {"type": "auto-done", "id": str(item.get("id") or "")[:64], "pageUrl": page[:300],
                "tried": [{"name": str(t.get("name") or "")[:40], "captured": bool(t.get("captured"))}
                          for t in tried[:20] if isinstance(t, dict)],
                "found": int(item.get("found") or 0) if isinstance(item.get("found"), int) else 0,
                "timeout": bool(item.get("timeout")), "broken": bool(item.get("broken"))}
    if path == "/auto-try":   # "download this aniplus episode page automatically" (show page menu, tests)
        ok = re.match(r"^https://(?:www\.)?aniplus\.co/episode/\d+$", page)
        return {"type": "auto-try", "pageUrl": page, "visible": bool(item.get("visible"))} if ok else None
    if path == "/visited":  # only aniplus show/episode pages are of interest
        ok = re.match(r"^https://(?:www\.)?aniplus\.co/(?:anime|episode)/\d+", page)
        return {"type": "visited", "pageUrl": page[:300]} if ok else None
    num = lambda v: float(v) if isinstance(v, (int, float)) and v >= 0 else 0.0  # noqa: E731
    return {"type": "watched", "pageUrl": page[:2048], "pageTitle": str(item.get("pageTitle") or "")[:500],
            "position": num(item.get("position")), "duration": num(item.get("duration"))}


def _ext_version() -> str:
    try:
        from paths import extension_dir
        return json.loads((extension_dir() / "manifest.json").read_text(encoding="utf-8")).get("version", "")
    except (OSError, ValueError, ImportError):
        return ""


class _Handler(BaseHTTPRequestHandler):
    server_version = "VideoCapture/1.0"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _reply(self, code: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/keepalive":   # the page in the window of a Chrome the app started (browser.py)
            page = ("<!doctype html><meta charset=utf-8><title>Video Capture</title><body style='font:15px Segoe UI;"
                    "background:#0f1116;color:#e7e9ef;padding:24px'>Video Capture is using Chrome for its work "
                    "(auto-download, Netflix). It closes by itself when done.").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if not _origin_ok(self.headers.get("Origin")):
            return self._reply(403, {"error": "forbidden"})
        if self.path == "/ping":
            return self._reply(200, {"app": "video-capture", "version": 1})
        if self.path == "/ext-version":   # the extension copy shipped with the app (the browser reloads if newer)
            return self._reply(200, {"version": _ext_version()})
        if self.path.split("?")[0] == "/auto-next":   # episode pages the app wants opened (each taken once)
            self.server.auto_polled = time.time()   # the extension is alive (Auto-download page shows it)
            w = re.search(r"[?&]w=(\d+)", self.path)   # Chrome windows of the user's own (browser.py)
            self.server.user_windows = int(w.group(1)) if w else None
            try:
                job = self.server.auto_jobs.pop(0)
            except IndexError:
                job = None
            cancel, self.server.auto_cancel = self.server.auto_cancel, []   # pages you stopped: close them
            return self._reply(200, {"job": job, "cancel": cancel})
        if self.path == "/netflix-next":   # a Netflix history sync the app wants (nightly / "Sync now"), taken once
            job, self.server.netflix_job = self.server.netflix_job, None
            return self._reply(200, {"job": job})
        if self.path == "/hidden":
            # URLs the app decided are not worth showing (single-quality parts of a
            # master playlist, ads) so the extension popup can hide them too.
            return self._reply(200, {"urls": list(self.server.hidden)})
        self._reply(404, {"error": "not found"})

    def do_POST(self):
        if not _origin_ok(self.headers.get("Origin")):
            return self._reply(403, {"error": "forbidden"})
        if self.path not in ("/capture", "/watched", "/anilist-auth", "/visited", "/show", "/auto-done", "/auto-try",
                             "/netflix-history", "/netflix-sync-now"):
            return self._reply(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > (MAX_NETFLIX if self.path == "/netflix-history" else MAX_BODY):
            return self._reply(400, {"error": "bad length"})
        try:
            item = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._reply(400, {"error": "bad json"})
        if self.path == "/netflix-sync-now":   # "read Netflix now" (the phone app; tests)
            self.server.events.put({"type": "netflix-sync-now"})
            return self._reply(200, {"ok": True})
        if self.path == "/netflix-history":   # every profile's viewing history (netflix.py checks each item)
            if not isinstance(item, dict) or not isinstance(item.get("report"), dict):
                return self._reply(400, {"error": "bad item"})
            self.server.events.put({"type": "netflix-history", "id": str(item.get("id") or "")[:64],
                                    "report": item["report"]})
            return self._reply(200, {"ok": True})
        if self.path in ("/watched", "/anilist-auth", "/visited", "/show", "/auto-done", "/auto-try"):
            event = _clean_event(self.path, item)
            if not event:
                return self._reply(400, {"error": "bad item"})
            self.server.events.put(event)
            return self._reply(200, {"ok": True})
        cleaned = _clean(item) if isinstance(item, dict) else None
        if not cleaned:
            return self._reply(400, {"error": "bad item"})
        self.server.captures.put(cleaned)
        self._reply(200, {"ok": True})


class _ExclusiveServer(ThreadingHTTPServer):
    # Python's default (SO_REUSEADDR) lets a second copy of the app bind the same
    # port on Windows without any error; then captures go to a random copy.
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class CaptureServer:
    """Runs the HTTP server on a background thread. New captures land in `.captures`."""

    def __init__(self, host: str = HOST, port: int = PORT):
        self.captures: "queue.Queue[dict]" = queue.Queue()
        self._httpd = _ExclusiveServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.captures = self.captures
        self.events: "queue.Queue[dict]" = queue.Queue()  # watched episodes, AniList sign-in
        self._httpd.events = self.events
        self._httpd.hidden = frozenset()
        self._httpd.auto_jobs = []
        self._httpd.auto_polled = 0.0
        self._httpd.auto_cancel = []
        self._httpd.netflix_job = None
        self._httpd.user_windows = None
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def extension_seen(self) -> float:
        """When the browser extension last asked for auto-download work (0 = not since the app started)."""
        return self._httpd.auto_polled

    @property
    def user_windows(self) -> int | None:
        """Chrome windows of the user's own, as the extension last said (None = not said)."""
        return self._httpd.user_windows

    @property
    def netflix_waiting(self) -> bool:
        return self._httpd.netflix_job is not None

    @property
    def auto_waiting(self) -> bool:
        return bool(self._httpd.auto_jobs)

    def ask_netflix(self, job: dict):
        """{id, since} for the extension (it asks every 30 s): read every profile's Netflix history."""
        self._httpd.netflix_job = job

    def offer_auto(self, job: dict):
        """{id, url} for the extension to open (it polls /auto-next every 30 s; several can wait)."""
        self._httpd.auto_jobs.append(job)

    def cancel_auto(self, job_id: str):
        """Stop an auto-download page: not offered yet -> dropped; open in the browser -> the extension closes
        its window at its next ask (within 30 s)."""
        before = len(self._httpd.auto_jobs)
        self._httpd.auto_jobs = [j for j in self._httpd.auto_jobs if j.get("id") != job_id]
        if len(self._httpd.auto_jobs) == before:
            self._httpd.auto_cancel = self._httpd.auto_cancel + [job_id]

    def set_hidden(self, urls):
        self._httpd.hidden = frozenset(urls)  # swapped atomically; read by handler threads

    def start(self):
        self._thread.start()

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()
