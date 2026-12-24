"""Everything the app DOES, with no window code: receives captures, analyzes streams,
decides what to show, runs the download queue (schedule, parallel limit, speed limit),
refreshes expired links, keeps the history and settings.

A window (or a test) drives it by calling poll() regularly (~4x per second) and
receives events through a listener object with any of these methods:

    item_changed(item)            an item was added or changed (tab: manager.tab_for(item))
    item_removed(item)            an item left the list
    ask_download(item, already)   a new video is ready: show the download popup
    status(text)                  one-line status text
    notify(title, text, error)    a download finished / failed
"""

import json
import queue
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import media_info
import naming
import nakama
from capture_server import PORT, CaptureServer
from fmt import fmt_duration, fmt_size
from downloader import Download, DownloadError, estimate_size
from http_engine import RATE, HttpError, Stopped
from logs import log, mask
from config import get as setting
from config import in_schedule

from paths import DATA_DIR

DATA_FILE = DATA_DIR / "captures.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
KEYS_FILE = DATA_DIR / "keys.json"
MIN_DURATION = 60            # seconds; shorter streams are treated as ads
VARIANT_GRACE = 4.0          # seconds to wait for a master playlist before showing a lone quality
MAX_ITEMS = 500              # not counting finished downloads, which are kept
HIDDEN_KEEP = 24 * 3600      # forget hidden helper rows after a day
CAPTURED_KEEP = 7 * 86400    # forget never-downloaded captures after a week (their links are dead anyway)
KEYS_KEEP = 24 * 3600
SENSITIVE = ("cookie", "auth", "token", "session", "signature", "key")
DOWNLOAD_STATES = ("queued", "downloading", "paused", "failed")
LINK_EXPIRED_HINTS = ("HTTP 401", "HTTP 403", "HTTP 404", "HTTP 410", "expired")


# ====================================================================== helpers
def url_dir(url: str) -> str:
    base = url.split("?", 1)[0].split("#", 1)[0]
    return base.rsplit("/", 1)[0] + "/"


def _ids(path: str) -> set[str]:
    """Long path parts that identify a key (video id, key id), e.g. 166353ad8f..., 5bb0b401..."""
    return {p for p in path.split("/") if len(p) >= 8}


def key_info(keys: list[dict], url: str) -> dict:
    """What we know about an AES key URL: {'keyHex': bytes-as-hex or None, 'headers': {...}}.

    The playlist's key link and the link the player really requested often differ
    (aniplus: player adds '/free/'; other sites add a per-session token), so key bytes
    are matched, best first, by: same URL > same folder > same server sharing the long
    id parts of the path. A wrong key can't slip through: verification rejects the file.
    Headers: same URL, else the newest key request to the same server + key path."""
    u = urlparse(url)
    newest_first = sorted(keys, key=lambda k: k["time"], reverse=True)
    same_host = [k for k in newest_first if urlparse(k["url"]).netloc == u.netloc]
    with_bytes = [k for k in same_host if k.get("keyHex")]

    key_hex = None
    for rule in (lambda kp: kp == u.path,
                 lambda kp: kp.rsplit("/", 1)[0] == u.path.rsplit("/", 1)[0],
                 lambda kp: bool(_ids(kp) & _ids(u.path))):
        match = next((k for k in with_bytes if rule(urlparse(k["url"]).path)), None)
        if match:
            key_hex = match["keyHex"]
            break

    prefix = "/".join(u.path.split("/")[:3])  # e.g. /api/key
    headers = next((k["headers"] for k in same_host if k["url"] == url and k.get("headers")), None) or \
        next((k["headers"] for k in same_host
              if k.get("headers") and "/".join(urlparse(k["url"]).path.split("/")[:3]) == prefix), None)
    return {"keyHex": key_hex, "headers": headers}


def scrub_headers(headers: dict) -> dict:
    """Keep header names (useful for bug reports) but drop login cookies / tokens."""
    return {k: ("(removed after download)" if any(s in k.lower() for s in SENSITIVE) else v)
            for k, v in headers.items()}


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def codec_name(q: dict) -> str:
    return media_info.codec_label(q.get("codecs", ""))


def parts_dir(item: dict) -> Path | None:
    job = item.get("job")
    return Path(job["output"] + ".parts") if job else None


def folder_size(path: Path | None) -> int:
    if not path or not path.is_dir():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


class _Silent:
    """Listener that ignores every event (used when nothing is attached)."""

    def __getattr__(self, name):
        return lambda *a, **k: None


class _Safe:
    """Wraps the window: an error while showing something is logged, but never interrupts
    the app's own work (receiving captures, running downloads, saving the list)."""

    def __init__(self, target):
        self._target = target

    def __getattr__(self, name):
        fn = getattr(self._target, name, None)
        if fn is None:
            return lambda *a, **k: None

        def call(*a, **k):
            try:
                return fn(*a, **k)
            except Exception:
                log.exception("window error in %s", name)
        return call


# ====================================================================== manager
class Manager:
    def __init__(self, port: int = PORT, data_file: Path = DATA_FILE, settings_file: Path = SETTINGS_FILE,
                 keys_file: Path = KEYS_FILE, listener=None):
        self.data_file, self.settings_file, self.keys_file = data_file, settings_file, keys_file
        self.listener = _Safe(listener) if listener else _Silent()
        self.items: list[dict] = []
        self.settings: dict = read_json(settings_file, {})
        self.keys: list[dict] = [k for k in read_json(keys_file, [])
                                 if time.time() * 1000 - k.get("time", 0) < KEYS_KEEP * 1000]
        self.active: dict[str, Download] = {}  # item id -> running download
        self._results: "queue.Queue[tuple[dict, dict, bool]]" = queue.Queue()
        self._finished: "queue.Queue[tuple[dict, str, object]]" = queue.Queue()
        self._timers: list[tuple[float, object]] = []
        self._last_schedule_check = 0.0
        self._closed = False
        self.finish_hooks: list = []   # fn(item, outcome, payload) after a download ends (auto-download, subtitles)
        RATE.set(setting(self.settings, "speed_limit_mbps") * 1048576)
        try:
            self.server = CaptureServer(port=port)
            self.server.start()
            self.server_status = f"Listening for the browser extension on 127.0.0.1:{port}"
        except OSError:
            self.server = None
            self.server_status = f"Port {port} is busy - is Video Capture already running?"
        log.info("app start: %s", self.server_status)

    # ------------------------------------------------------------------ basics
    def start(self):
        """Load saved items (call after the listener is attached)."""
        self._load()

    def find(self, item_id: str) -> dict | None:
        return next((x for x in self.items if x["id"] == item_id), None)

    def tab_for(self, item: dict) -> str | None:
        if item.get("hidden"):
            return None
        state = item.get("job_state")
        if state == "done":
            return "finished"
        if state in DOWNLOAD_STATES:
            return "downloads"
        return "captured"

    def group(self, item: dict) -> str:
        return (item.get("job") or {}).get("group") or naming.group_label(item.get("pageTitle") or "",
                                                                          item.get("pageUrl", ""))

    def counts(self) -> dict:
        c = {"captured": 0, "downloads": 0, "finished": 0}
        for x in self.items:
            t = self.tab_for(x)
            if t:
                c[t] += 1
        return c

    def _changed(self, item: dict):
        self.listener.item_changed(item)

    def _after(self, seconds: float, fn):
        self._timers.append((time.monotonic() + seconds, fn))

    # ------------------------------------------------------------------ main loop
    def poll(self):
        """Call ~4 times per second from the window (or a test)."""
        if self._closed:
            return
        changed = False
        if self.server:
            while True:
                try:
                    item = self.server.captures.get_nowait()
                except queue.Empty:
                    break
                if item["kind"] == "key":
                    self._remember_key(item)
                    continue
                if any(x["url"] == item["url"] for x in self.items):
                    continue
                item.update(id=uuid.uuid4().hex, status="Analyzing…", info=None, hidden=None)
                self.items.append(item)
                log.info("captured %s from %s (%s)", item["kind"], mask(item.get("pageUrl", "")), mask(item["url"]))
                self._changed(item)
                self._analyze(item, popup=True)
                changed = True
        while True:
            try:
                item, info, popup = self._results.get_nowait()
            except queue.Empty:
                break
            if item in self.items:
                self._on_analyzed(item, info, popup)
                changed = True
        while True:
            try:
                item, outcome, payload = self._finished.get_nowait()
            except queue.Empty:
                break
            self._on_download_finished(item, outcome, payload)
            changed = True
        now = time.monotonic()
        due = [t for t in self._timers if t[0] <= now]
        if due:
            self._timers = [t for t in self._timers if t[0] > now]
            for _, fn in due:
                fn()
            changed = True
        if now - self._last_schedule_check > 2:
            self._last_schedule_check = now
            self._check_schedule()
        self._update_progress()
        if changed:
            self._save()

    # ------------------------------------------------------------------ analysis
    def _analyze(self, item: dict, popup: bool):
        def work():
            self._results.put((item, media_info.analyze(item), popup))
        threading.Thread(target=work, daemon=True).start()

    def _masters(self):
        return [x for x in self.items if (x.get("info") or {}).get("role") == "master"]

    def _covered(self, item: dict) -> bool:
        """True if this single-quality playlist belongs to a master playlist we already have."""
        for m in self._masters():
            if m is item:
                continue
            if item["url"] in m["info"]["children"]:
                return True
            # Same page and inside the master's folder (e.g. .../current/1080p/index.m3u8
            # under .../current/master.m3u8) - covers renamed/re-signed variant links.
            if item.get("pageUrl") == m.get("pageUrl") and item["url"].startswith(url_dir(m["url"])):
                return True
        return False

    def _hide(self, item: dict, reason: str):
        item["hidden"] = reason
        item["hidden_at"] = time.time()
        log.info("hidden (%s): %s", reason, mask(item["url"]))
        self._changed(item)
        self._sync_hidden()

    def _sync_hidden(self):
        if self.server:
            self.server.set_hidden(x["url"] for x in self.items if x.get("hidden"))

    def _on_analyzed(self, item: dict, info: dict, popup: bool):
        item["info"] = info
        role = info["role"]
        if role == "error":
            log.warning("analysis failed: %s (%s)", info["error"], mask(item["url"]))
            item["status"] = "Error: " + info["error"]
            item["hidden"] = None
            self._changed(item)
            return
        log.info("analyzed %s: %s | %d qualities | %.0fs | audio %d | subs %d | drm=%s", role, mask(item["url"]),
                 len(info.get("qualities", [])), info.get("duration") or 0, len(info.get("audio", [])),
                 len(info.get("subs", [])), info.get("drm"))

        dur = info.get("duration") or 0
        if role in ("master", "variant") and dur and not info.get("live") and dur < MIN_DURATION:
            self._hide(item, f"ad / short clip ({dur:.0f}s)")
            return
        if role == "variant":
            if self._covered(item):
                self._hide(item, "part of a master playlist")
                return
            item["status"] = "Waiting for master playlist…"
            self._changed(item)
            self._after(VARIANT_GRACE, lambda: self._resolve_variant(item, popup))
            return
        if role == "master":
            for x in self.items:  # a new master hides its single-quality parts already in the list
                if (x.get("info") or {}).get("role") == "variant" and not x.get("hidden") and \
                        x.get("job_state") is None and self._covered(x):
                    self._hide(x, "part of a master playlist")
        self._make_ready(item, popup)

    def _resolve_variant(self, item: dict, popup: bool):
        if item not in self.items or item.get("hidden") or item.get("job_state"):
            return
        if self._covered(item):
            self._hide(item, "part of a master playlist")
        else:
            self._make_ready(item, popup)

    def _make_ready(self, item: dict, popup: bool):
        if popup and self._refresh_link(item):
            return  # used as a fresh link for an earlier download - no popup
        item["hidden"] = None
        item["status"] = self.ready_status(item)
        self._changed(item)
        self._sync_hidden()
        if popup:
            self.listener.ask_download(item, self.already_downloaded(item))

    @staticmethod
    def ready_status(item: dict) -> str:
        info = item.get("info") or {}
        if info.get("drm"):
            return "DRM protected - cannot download"
        state = item.get("job_state")
        if state == "done":
            r = item.get("result", {})
            return f"Done & verified · {fmt_size(r.get('size', 0))}" + (" (with notes)" if r.get("warnings") else "")
        if state == "failed":
            return "Failed: " + item.get("error", "")
        if state == "paused":
            return "Paused"
        if state == "queued":
            return "Queued"
        if info.get("role") == "variant":
            return "Ready · single quality, sound not guaranteed"
        if info.get("live"):
            return "Ready (live stream)"
        return "Ready"

    def already_downloaded(self, item: dict) -> list[dict]:
        p = naming.parse_title(item.get("pageTitle") or "", item.get("pageUrl", ""))
        out = []
        for x in self.items:
            if x.get("job_state") != "done" or x is item:
                continue
            xp = naming.parse_title(x.get("pageTitle") or "", x.get("pageUrl", ""))
            if x.get("pageUrl") == item.get("pageUrl") or \
                    (p["series"] and (xp["series"], xp["season"], xp["episode"]) ==
                     (p["series"], p["season"], p["episode"])):
                out.append(x)
        return out

    # ------------------------------------------------------------------ fresh links
    def _refresh_link(self, new: dict) -> bool:
        """Links expire (aniplus: ~30 min). When the same video is played again, give its
        fresh link to a failed/paused download of it and resume from the pieces on disk."""
        ni = new["info"]
        host = urlparse(new["url"]).netloc
        for old in self.items:
            if old is new or old["id"] in self.active or old.get("job_state") not in ("failed", "paused"):
                continue
            if old.get("pageUrl") != new.get("pageUrl") or old["kind"] != new["kind"] or \
                    urlparse(old["url"]).netloc != host or (old.get("info") or {}).get("role") != ni["role"]:
                continue  # different video, or a different server (its pieces would not fit)
            q_old = old["job"]["quality"]
            if ni["role"] == "master":
                same = [q for q in ni["qualities"] if q.get("height") == q_old.get("height")
                        and codec_name(q) == codec_name(q_old)]
                match = min(same, key=lambda q: abs(q.get("bandwidth", 0) - q_old.get("bandwidth", 0)), default=None)
            elif ni["role"] == "variant":
                def tail(u):
                    return "/".join(urlparse(u).path.split("/")[-2:])
                match = ni["qualities"][0] if tail(old["url"]) == tail(new["url"]) else None
            else:
                match = ni["qualities"][0] if (old.get("size") or 0) == (new.get("size") or 0) else None
            if not match:
                continue
            a_old = old["job"].get("audio")
            old.update(url=new["url"], headers=new["headers"], info=ni, time=new.get("time"))
            old["job"]["quality"] = match
            if a_old:
                tracks = [a for a in ni["audio"] if a.get("uri")]
                old["job"]["audio"] = next((a for a in tracks if a.get("lang") == a_old.get("lang")
                                            and a.get("name") == a_old.get("name")),
                                           next((a for a in tracks if a.get("default")), a_old))
            old["job"]["subs"] = ni["subs"]
            old["job_state"] = "queued"
            old.pop("error", None)
            old["status"] = self.ready_status(old)
            name = Path(old["job"]["output"]).name
            log.info("fresh link for %s: %s", name, mask(new["url"]))
            self._changed(old)
            self._hide(new, f"fresh link used to resume {name}")
            self.listener.status(f"Fresh link received - resuming {name}")
            self._pump()
            return True
        return False

    # ------------------------------------------------------------------ keys
    def _remember_key(self, cap: dict):
        """The player's own key request: keep its headers / key bytes for downloads."""
        old = next((k for k in self.keys if k["url"] == cap["url"]), {})
        self.keys = [k for k in self.keys if k["url"] != cap["url"]][-49:]
        self.keys.append({"url": cap["url"],
                          "headers": cap["headers"] or old.get("headers") or {},   # merge the two capture kinds
                          "keyHex": cap.get("keyHex") or old.get("keyHex"),
                          "time": cap.get("time") or time.time() * 1000})
        log.info("key captured: %s (%s)", mask(cap["url"]), "bytes" if cap.get("keyHex") else "request headers")
        write_json(self.keys_file, self.keys)
        resumed = 0
        for item in self.items:  # a download that failed on its key can now continue
            if item.get("job_state") == "failed" and "decryption key" in item.get("error", ""):
                item["job_state"] = "queued"
                item.pop("error", None)
                item["status"] = self.ready_status(item)
                self._changed(item)
                resumed += 1
        if resumed:
            log.info("key arrived - resuming %d download(s)", resumed)
            self.listener.status(f"Got the player's key - resuming {resumed} download(s)")
            self._save()
            self._pump()

    def key_lookup(self, url: str) -> dict:
        info = key_info(self.keys, url)
        log.info("key lookup %s -> %s", mask(url), "bytes" if info["keyHex"] else
                 ("headers only" if info["headers"] else "nothing"))
        return info

    # ------------------------------------------------------------------ download queue
    def queue_download(self, item: dict, job: dict) -> bool:
        if item["id"] in self.active:
            return False
        item["job"] = job
        item["job_state"] = "queued"
        for k in ("result", "error", "progress", "finished_at"):
            item.pop(k, None)
        item["status"] = self.ready_status(item)
        log.info("queued %s (%s)", Path(job["output"]).name, job["quality"]["label"])
        self._changed(item)
        self._save()
        self.save_settings()
        self._pump()
        return True

    def _may_start(self, item: dict) -> bool:
        return item["job"].get("ignore_schedule") or in_schedule(self.settings)

    def _pump(self):
        """Start queued downloads while there is a free slot (and the schedule allows)."""
        limit = setting(self.settings, "max_parallel")
        for item in self.items:
            if len(self.active) >= limit:
                return
            if item.get("job_state") != "queued" or item["id"] in self.active:
                continue
            if item["kind"] == "mega" and nakama.mega_wait():
                text = f"Waiting for MEGA's free allowance - tries again at {nakama.mega_until_text()}"
                if item.get("status") != text:
                    item["status"] = text
                    self._changed(item)
                continue
            if not self._may_start(item):
                text = (f"Waiting for schedule ({setting(self.settings, 'schedule_from')}–"
                        f"{setting(self.settings, 'schedule_to')})")
                if item.get("status") != text:
                    item["status"] = text
                    self._changed(item)
                continue
            busy = {Path(d.job["output"]).resolve() for d in self.active.values()}
            if Path(item["job"]["output"]).resolve() in busy:
                continue  # same file already downloading (shared pieces folder) - wait for it
            kind = Download
            if item["kind"] == "torrent":
                from torrents import TorrentDownload as kind
            elif item["kind"] == "mega":
                kind = nakama.MegaDownload
            d = kind(item, item["job"], key_lookup=self.key_lookup)
            self.active[item["id"]] = d
            item["job_state"] = "downloading"
            item["status"] = "Starting…"
            self._changed(item)
            threading.Thread(target=self._run_download, args=(item, d), daemon=True,
                             name="dl-" + item["id"][:6]).start()

    def _check_schedule(self):
        """Pause downloads when the schedule window closes; start queued ones when it opens."""
        if not in_schedule(self.settings):
            for item_id, d in list(self.active.items()):
                item = self.find(item_id)
                if item and not item["job"].get("ignore_schedule") and not item.get("schedule_stop"):
                    item["schedule_stop"] = True  # goes back to the queue, not to "paused"
                    log.info("schedule window closed - pausing %s", Path(item["job"]["output"]).name)
                    d.stop()
        self._pump()

    def _run_download(self, item: dict, d: Download):
        try:
            self._finished.put((item, "done", d.run()))
        except Stopped:
            self._finished.put((item, "paused", None))
        except nakama.MegaLimit:
            self._finished.put((item, "queued", None))   # stays in the line; _pump starts it when MEGA is back
        except (DownloadError, HttpError) as e:
            self._finished.put((item, "failed", str(e)))
        except Exception as e:  # never let a worker die silently
            log.exception("unexpected error in download")
            self._finished.put((item, "failed", f"unexpected error: {e!r}"))

    def _on_download_finished(self, item: dict, outcome: str, payload):
        self.active.pop(item["id"], None)
        name = Path(item["job"]["output"]).name
        if outcome == "paused" and item.pop("schedule_stop", False):
            outcome = "queued"  # stopped by the schedule: continue automatically later
        item.pop("schedule_stop", None)
        item["job_state"] = outcome
        if outcome == "done":
            item["result"] = payload
            item["finished_at"] = time.time()
            item["progress"] = {"done": payload["size"], "total": payload["size"]}
            item["headers"] = scrub_headers(item["headers"])  # login cookies/tokens no longer needed
            item["headers_scrubbed"] = True
            self.listener.status(f"Finished: {name} - " + "; ".join(payload["checks"]))
            self.listener.notify("Download finished ✓", f"{name}\n{fmt_size(payload['size'])}, verified: "
                                                        f"full length, video + sound", False)
        elif outcome == "failed":
            item["error"] = payload
            log.warning("download failed: %s: %s", name, payload)
            self.listener.notify("Download failed", f"{name}\n{payload[:150]}", True)
        else:
            log.info("download %s: %s", outcome, name)
        if item in self.items:
            item["status"] = self.ready_status(item)
            if outcome == "failed" and any(h in payload for h in LINK_EXPIRED_HINTS):
                item["status"] += "  → play the video again to continue"
            self._changed(item)
        self._save()
        for hook in self.finish_hooks:
            try:
                hook(item, outcome, payload)
            except Exception:
                log.exception("after-download hook")
        self._pump()

    def _update_progress(self):
        for item_id, d in list(self.active.items()):
            item = self.find(item_id)
            if not item:
                continue
            p = d.progress
            est = p.estimated_total() or item["job"].get("estimate") or 0
            prog = {"done": p.done_bytes, "total": est, "speed": p.speed, "eta": None,
                    "connections": p.connections, "parts": (p.done_parts, p.total_parts), "phase": p.phase}
            if p.phase == "Downloading":
                if p.speed > 0 and est:
                    prog["eta"] = max(0.0, est - p.done_bytes) / p.speed
                text = "Downloading"
            else:
                text = {"Merging": "Merging into one file…", "Verifying": "Verifying the file…"}.get(
                    p.phase, p.phase + "…")
            item["progress"], item["status"] = prog, text
            self._changed(item)

    def overall(self) -> dict:
        """Totals for the status bar / tray: number running, average %, total speed."""
        fr, n = 0.0, 0
        for item_id, d in self.active.items():
            p = d.progress
            est = p.estimated_total() or (self.find(item_id) or {}).get("job", {}).get("estimate") or 0
            if p.phase == "Downloading":
                fr += min(0.999, p.done_bytes / est) if est else (p.done_parts / p.total_parts if p.total_parts else 0)
            elif p.phase in ("Merging", "Verifying"):
                fr += 1.0
            n += 1
        return {"running": n, "percent": fr / n * 100 if n else 0.0,
                "speed": sum(d.progress.speed for d in self.active.values())}

    # ------------------------------------------------------------------ actions
    def stop(self, items: list[dict]):
        for item in items:
            if item["id"] in self.active:
                self.active[item["id"]].stop()  # pieces stay on disk; Resume continues
                item["status"] = "Stopping…"
                self._changed(item)
            elif item.get("job_state") == "queued":
                item["job_state"] = "paused"
                item["status"] = self.ready_status(item)
                self._changed(item)
        self._save()

    def resume(self, items: list[dict]):
        for item in items:
            if item.get("job") and item.get("job_state") in ("paused", "failed") and item["id"] not in self.active:
                item["job_state"] = "queued"
                item.pop("error", None)
                item["status"] = self.ready_status(item)
                self._changed(item)
        self._save()
        self._pump()

    def recheck(self, items: list[dict]):
        for item in items:
            if item["id"] in self.active:
                continue
            item["status"] = "Analyzing…"
            self._changed(item)
            self._analyze(item, popup=False)

    def leftover_bytes(self, items: list[dict]) -> int:
        """Size of downloaded pieces that removing these (unfinished) downloads would leave behind."""
        return sum(folder_size(parts_dir(x)) for x in items if x.get("job") and x.get("job_state") != "done")

    def clear_downloaded_captures(self, page_url: str | None = None) -> int:
        """Captured links (other servers, old expired links) of episode pages that are already downloaded:
        not needed any more, so they leave the Captured list. Only captures that were never downloaded."""
        def norm(u):
            return (u or "").split("#")[0].split("?")[0].rstrip("/").replace("://www.", "://")
        done = {norm(i.get("pageUrl")) for i in self.items if i.get("job_state") == "done" and i.get("pageUrl")}
        if page_url is not None:
            done &= {norm(page_url)}
        done.discard("")
        extra = [i for i in self.items if not i.get("job_state") and i.get("kind") != "key"
                 and norm(i.get("pageUrl")) in done and i["id"] not in self.active]
        return self.remove(extra) if extra else 0

    def remove(self, items: list[dict], delete_pieces: bool = False) -> int:
        """Remove items from the list (never running ones). Returns how many were removed.
        delete_pieces: also delete the downloaded pieces of unfinished downloads.
        Finished video files are never deleted."""
        removed = 0
        for it in items:
            if it["id"] in self.active or it not in self.items:
                continue
            self.items.remove(it)
            removed += 1
            self.listener.item_removed(it)
            if delete_pieces and it.get("job") and it.get("job_state") != "done":
                pdir = parts_dir(it)
                out = Path(it["job"]["output"])
                if pdir and pdir.is_dir():
                    shutil.rmtree(pdir, ignore_errors=True)
                    log.info("deleted pieces of %s", out.name)
                out.with_name(out.stem + ".merging.mkv").unlink(missing_ok=True)
            # also forget its hidden helper rows (quality links of this master, used fresh links)
            for h in [x for x in self.items if x.get("hidden") and x.get("pageUrl") == it.get("pageUrl")
                      and urlparse(x["url"]).netloc == urlparse(it["url"]).netloc]:
                self.items.remove(h)
        self._save()
        self._sync_hidden()
        return removed

    # ------------------------------------------------------------------ settings & storage
    def save_settings(self):
        write_json(self.settings_file, self.settings)
        RATE.set(setting(self.settings, "speed_limit_mbps") * 1048576)
        self._check_schedule()

    def _load(self):
        now = time.time()
        for it in read_json(self.data_file, []):
            if not isinstance(it, dict) or "url" not in it:
                continue
            age = now - (it.get("time") or 0) / 1000
            if it.get("hidden") and now - it.get("hidden_at", (it.get("time") or 0) / 1000) > HIDDEN_KEEP:
                continue  # old helper rows
            if not it.get("job") and age > CAPTURED_KEEP:
                continue  # never downloaded and its link is long dead
            it.setdefault("id", uuid.uuid4().hex)
            it.setdefault("info", None)
            it.setdefault("hidden", None)
            if it.get("job_state") in ("queued", "downloading"):
                # app was closed mid-download; pieces are kept. MEGA links don't expire (and may wait hours for
                # the allowance): those just go on
                it["job_state"] = "queued" if it.get("kind") == "mega" else "paused"
            if it.get("job_state") == "done" and not it.get("headers_scrubbed"):
                it["headers"] = scrub_headers(it.get("headers", {}))
                it["headers_scrubbed"] = True
            self.items.append(it)
            if it.get("hidden"):
                continue
            if it["info"] is None:  # captured by an older version: read it now, no popup
                it["status"] = "Analyzing…"
                self._analyze(it, popup=False)
            elif not it.get("status", "").startswith("Error"):
                it["status"] = self.ready_status(it)
            self._changed(it)
        self._sync_hidden()
        write_json(self.keys_file, self.keys)
        log.info("loaded %d items (%s)", len(self.items), self.counts())

    def _save(self):
        rest = [x for x in self.items if x.get("job_state") != "done"]  # finished downloads are always kept
        if len(rest) > MAX_ITEMS:
            drop = {id(x) for x in rest[: len(rest) - MAX_ITEMS] if x["id"] not in self.active}
            self.items = [x for x in self.items if id(x) not in drop]
        write_json(self.data_file, self.items)

    def close(self):
        """Stop downloads (pieces are kept), save, stop listening."""
        self._closed = True
        for item_id, d in self.active.items():
            d.stop()
            item = self.find(item_id)
            if item:
                item["job_state"] = "paused"
        self._save()
        if self.server:
            self.server.stop()
        log.info("app closed")
