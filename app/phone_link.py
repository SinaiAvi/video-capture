"""Phone link: the Anime Tracker phone app talks to THIS PC - no cloud database, nothing paid.

A small JSON API on its own port (9615), reachable from the home Wi-Fi and - away from home - through
Tailscale (free for personal use: the phone reaches the PC at its 100.x.y.z address, encrypted, no port
forwarding). Off until switched on in Settings → Phone. Every request needs the pairing code ("token",
`settings.json` `phone_token`), shown as a QR code in Settings; the phone scans it once.

    GET  /api/hello                 {"app": "video-capture", "api": 1, "name": <PC name>}
    GET  /api/downloaded            {"shows": {"<AniList id>": {"<episode>": {"size": bytes, "name": file,
                                     "copies": {"fast": bytes, ...} (4K copies, if any)}}}, "play4k": setting,
                                     "busy": [{"id", "ep", "state": "line"|"chrome"|"downloading", "progress"}]}
    GET  /api/clean                 videos on the PC that can be deleted: {items, drives}
    POST /api/clean                 {"ids": [...], "what": "all"|"copies", "forever": false} -> deletes those
    GET  /api/status                auto-download: paused, Chrome seen, in Chrome now, line, history
    POST /api/download              {"id": <AniList id>, "episodes": [3, 4]} or {"id": .., "season": true}
                                    -> into the auto-download line (best free server, no window)
    GET  /api/file/<id>/<episode>   the downloaded file (HTTP range requests -> the phone can seek); its 4K copy
                                    when there is one (setting play_4k, upscale.pick_copy with ?hz=<phone's Hz>),
                                    ?original=1 = the episode's own file, ?smooth=0 = never the 4K 144 one,
                                    ?copy=fast|best|smooth|original = that one (the player's version menu). ETag + If-Range: a resumed copy never
                                    mixes two files.
    GET  /api/position/<id>/<ep>    where that file was stopped (PC player, VLC & co., or the phone): pos, dur, updated
    POST /api/position              {"id", "ep", "pos", "dur", "final"} from the phone's player -> resume on the PC
    GET  /api/anilist               the PC's AniList sign-in {token, user} (a TV has no browser to sign in)
  Without the code (a TV finding and pairing with the PC - no camera for the QR code):
    GET  /api/ping                  {"app": "video-capture", "name": <PC name>}: "is this a Video Capture PC?"
    POST /api/pair                  {"device": "Living room TV"} -> {"request": id}; the PC asks "Allow?"
    GET  /api/pair/<id>             {"state": "waiting"|"denied"|"expired"|"ok", "link": pc-link (once, if ok)}
    GET  /api/link/<id>/<ep>        the exact aniplus episode page (Library.watch_link): {url, exact, message}
    GET  /api/intro/<id>/<ep>?len=s intro / recap / credits times (AniSkip by MAL id, intros.py): {segments}

Resources: an idle ThreadingHTTPServer (a few MB, no CPU); nothing on the PC polls - the phone asks.
Requests are answered from the UI thread's data (`_Ui.run`), files are streamed from the server thread.
"""

import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlparse, parse_qs

from PySide6.QtCore import QObject, Qt, Signal
from shiboken6 import isValid

from logs import log

PORT = int(os.environ.get("VC_PHONE_PORT", "9615"))
TOKEN_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"   # no 0/o, 1/l/i: easy to type from the screen
MAX_BODY = 64 * 1024
BAD_LIMIT = 20          # wrong codes from one address within BAD_WINDOW -> locked out for BAD_WINDOW
BAD_WINDOW = 600
CHUNK = 256 * 1024
PAIR_WAIT = 180         # a pairing request waits this long for "Allow" on the PC
PAIR_LIMIT = 5          # pairing requests from one address within BAD_WINDOW


def new_token() -> str:
    return "".join(secrets.choice(TOKEN_CHARS) for _ in range(16))


def is_tailscale(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10")
    except ValueError:
        return False


def addresses() -> list[str]:
    """This PC's IPv4 addresses the phone may reach: home network first, then Tailscale (100.x)."""
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:   # the address of the default route (a UDP "connect" sends nothing)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.add(s.getsockname()[0])
    except OSError:
        pass
    ips = [ip for ip in found if not ip.startswith(("127.", "169.254.", "0."))]

    def rank(ip):
        a = ipaddress.ip_address(ip)
        return (0 if a.is_private and not is_tailscale(ip) and ip.startswith("192.168.") else
                1 if a.is_private and not is_tailscale(ip) else 2 if is_tailscale(ip) else 3, ip)
    return sorted(ips, key=rank)


_public_cache: dict = {}


def public_networks(max_age: float = 20.0) -> list[str]:
    """Networks this PC is on that Windows calls "Public" (not Tailscale). Windows Firewall's rule for Video
    Capture usually allows only Private networks (the "Allow access?" box's default), so on these the TV / phone
    can't connect - they need to be set to Private, or reached through Tailscale."""
    now = time.time()
    if now - _public_cache.get("t", 0) < max_age:
        return _public_cache["v"]
    names: list[str] = []
    if os.name == "nt":
        import subprocess
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq 'Public' -and "
                                "$_.InterfaceAlias -notlike '*Tailscale*' } | ForEach-Object { $_.Name }"],
                               capture_output=True, text=True, timeout=10, creationflags=0x08000000)
            names = [x.strip() for x in r.stdout.splitlines() if x.strip()]
        except (OSError, subprocess.SubprocessError):
            pass
    _public_cache.update(t=now, v=names)
    return names


def pair_link(token: str, hosts: list[str], port: int = PORT, name: str = "") -> str:
    """What the QR code holds; the phone opens it (camera app or the in-app scanner)."""
    return (f"animetracker://pc-link?n={quote(name or socket.gethostname())}&p={port}"
            f"&h={quote(','.join(hosts), safe=',')}&t={token}")


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """'bytes=a-b' / 'bytes=a-' / 'bytes=-n' -> (first, last) inclusive; None = whole file; (-1, -1) = bad."""
    if not header:
        return None
    m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header)
    if not m or (not m.group(1) and not m.group(2)):
        return (-1, -1)
    if not m.group(1):
        n = int(m.group(2))
        return (max(0, size - n), size - 1) if n > 0 else (-1, -1)
    first = int(m.group(1))
    last = int(m.group(2)) if m.group(2) else size - 1
    if first >= size or last < first:
        return (-1, -1)
    return first, min(last, size - 1)


class _Ui(QObject):
    """Server thread -> UI thread: run(fn) runs fn on the UI thread and returns its result."""
    _go = Signal(object)

    def __init__(self):
        super().__init__()
        self._go.connect(lambda job: job(), Qt.QueuedConnection)

    def run(self, fn, timeout: float = 15):
        box, done = {}, threading.Event()

        def job():
            try:
                box["v"] = fn()
            except Exception as e:   # noqa: BLE001 - reported to the phone as a 500
                log.exception("phone link: %s", e)
                box["e"] = e
            done.set()
        self._go.emit(job)
        if not done.wait(timeout):
            raise TimeoutError("the app is busy")
        if "e" in box:
            raise box["e"]
        return box["v"]


class PhoneLink:
    """Owned by the main window (`w.lib`, `w.m`, `w.auto`, `w.status`)."""

    def __init__(self, window, port: int = PORT):
        self.w = window
        self.port = port
        self.ui = _Ui()
        self.httpd = None
        self.error = ""
        self.last_seen = 0.0       # when the phone last asked something (Settings shows it)
        self.last_phone = ""
        self._bad: dict[str, list[float]] = {}
        self._pages: dict[str, tuple] = {}   # aniplus episode page id -> (AniList id, episode) asked by the phone
        self._pairs: dict[str, dict] = {}    # pairing requests (TV): id -> {state, device, ip, t}
        self._pair_tries: dict[str, list[float]] = {}
        self.ask_pair = self._ask_pair       # (device, ip, answer(bool)) - shows "Allow?" on the PC (tests replace it)

    # ------------------------------------------------------------------ settings
    @property
    def settings(self) -> dict:
        return self.w.m.settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("phone_link"))

    @property
    def token(self) -> str:
        t = self.settings.get("phone_token")
        if not isinstance(t, str) or len(t) < 12:
            t = self.settings["phone_token"] = new_token()
            self.w.m.save_settings()
        return t

    def new_token(self) -> str:
        """A new pairing code: the phone has to scan it again (the old one stops working at once)."""
        self.settings["phone_token"] = new_token()
        self.w.m.save_settings()
        return self.settings["phone_token"]

    def set_enabled(self, on: bool):
        self.settings["phone_link"] = bool(on)
        self.w.m.save_settings()
        self.apply()

    def link(self) -> str:
        return pair_link(self.token, addresses(), self.port)

    # ------------------------------------------------------------------ server
    def apply(self):
        """Start or stop the server to match the setting."""
        if self.enabled and not self.httpd:
            self.start()
        elif not self.enabled and self.httpd:
            self.stop()

    def start(self, host: str = "0.0.0.0"):
        if self.httpd:
            return
        try:
            httpd = _Server((host, self.port), _Handler)
        except OSError as e:
            self.error = f"Port {self.port} is busy ({e.strerror or e})"
            log.info("phone link: %s", self.error)
            return
        httpd.daemon_threads = True
        httpd.link = self
        self.httpd, self.error = httpd, ""
        threading.Thread(target=httpd.serve_forever, daemon=True, name="phone-link").start()
        log.info("phone link: listening on port %d (%s)", self.port, ", ".join(addresses()))
        threading.Thread(target=self._warn_public, daemon=True).start()

    def _warn_public(self):
        pubs = public_networks()
        if pubs:
            log.info("phone link: public network(s) %s - Windows Firewall blocks the phone / TV there", pubs)
            msg = (f"Phone / TV link: \"{', '.join(pubs)}\" is a Public network for Windows, so the firewall "
                   "blocks the TV and phone on it (Tailscale still works). At home, set it to Private.")
            try:
                self.ui.run(lambda: self.w.status(msg))
            except Exception:  # noqa: BLE001
                pass

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
            log.info("phone link: stopped")

    @property
    def running(self) -> bool:
        return self.httpd is not None

    # ------------------------------------------------------------------ auth
    def allowed(self, ip: str, given: str | None) -> bool | None:
        """True = right code; False = wrong; None = this address is locked out for a while."""
        now = time.time()
        bad = [t for t in self._bad.get(ip, []) if now - t < BAD_WINDOW]
        self._bad[ip] = bad
        if len(bad) >= BAD_LIMIT:
            return None
        if given and hmac.compare_digest(given.encode(), self.token.encode()):
            return True
        bad.append(now)
        return False

    # ------------------------------------------------------------------ pairing without a camera (TV)
    def pair_request(self, ip: str, device: str) -> dict:
        """A TV asks to link: the PC shows "Allow?"; on yes the TV gets the same link the QR code holds."""
        now = time.time()
        tries = [t for t in self._pair_tries.get(ip, []) if now - t < BAD_WINDOW]
        if len(tries) >= PAIR_LIMIT:
            return {"error": "too many pairing requests - wait 10 minutes"}
        self._pair_tries[ip] = tries + [now]
        for k, p in list(self._pairs.items()):
            if now - p["t"] > PAIR_WAIT or (p["ip"] == ip and p["state"] == "waiting"):
                if p["state"] == "waiting":
                    p["state"] = "expired"
                if now - p["t"] > PAIR_WAIT * 2:
                    self._pairs.pop(k, None)
        device = (device or "A device").strip()[:60] or "A device"
        rid = secrets.token_urlsafe(12)
        self._pairs[rid] = {"state": "waiting", "device": device, "ip": ip, "t": now}

        def answer(ok: bool, rid=rid):
            p = self._pairs.get(rid)
            if p and p["state"] == "waiting" and time.time() - p["t"] <= PAIR_WAIT:
                p["state"] = "ok" if ok else "denied"
                log.info("phone link: pairing %s from %s: %s", p["device"], ip, p["state"])
        self.ask_pair(device, ip, answer)
        return {"request": rid}

    def pair_state(self, rid: str) -> dict:
        p = self._pairs.get(rid)
        if not p:
            return {"state": "expired"}
        if p["state"] == "waiting" and time.time() - p["t"] > PAIR_WAIT:
            p["state"] = "expired"
        if p["state"] == "ok":
            self._pairs.pop(rid, None)   # the link is handed over once
            return {"state": "ok", "link": self.link()}
        return {"state": p["state"]}

    def _ask_pair(self, device: str, ip: str, answer):
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(QMessageBox.Question, "Link a device",
                          f"\"{device}\" ({ip}) wants to link with this PC.\n\n"
                          "It will see your downloads, play them, ask for downloads and use the AniList "
                          "account this PC is signed in with.\n\nAllow it?",
                          QMessageBox.Yes | QMessageBox.No, self.w if hasattr(self.w, "isVisible") else None)
        box.button(QMessageBox.Yes).setText("Allow")
        box.button(QMessageBox.No).setText("Don't allow")
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.setWindowFlag(Qt.WindowStaysOnTopHint)
        box.finished.connect(lambda r: answer(r == QMessageBox.Yes))
        self._pair_box = box   # keep it alive (no parent window: Python would drop it at once)
        box.show()
        box.raise_()
        box.activateWindow()
        try:
            self.w.notify("Video Capture", f"{device} wants to link with this PC - Allow?", False)
        except Exception:   # noqa: BLE001
            pass

    def anilist(self) -> dict:
        lib = self.w.lib
        tok, user = getattr(lib, "token", None), getattr(lib, "user", None)
        return {"token": tok, "user": user} if tok and user else {}

    # ------------------------------------------------------------------ answers (UI thread)
    def hello(self) -> dict:
        return {"app": "video-capture", "api": 1, "name": socket.gethostname()}

    def _episode_of(self, url: str):
        import nakama
        if nakama.episode_of(url):
            return nakama.ANILIST_ID, nakama.episode_of(url)
        m = re.search(r"/episode/(\d+)", url or "")
        known = (self.w.lib.episode_ids.get(m.group(1)) or self._pages.get(m.group(1))) if m else None
        return (int(known[0]), int(known[1])) if known else (None, None)

    def downloaded(self) -> dict:
        import upscale
        shows = {}
        for mid, eps in self.w.lib.downloaded(self.w.m.items).items():
            row = {}
            for ep, path in eps.items():
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue
                row[str(ep)] = {"size": size, "name": Path(path).name}
                have = upscale.copies(path)   # the player can pick: original or one of these
                if have:
                    row[str(ep)]["copies"] = {e: p.stat().st_size for e, p in have.items() if p.exists()}
            if row:
                shows[str(mid)] = row
        return {"shows": shows, "busy": self._busy(), "play4k": bool(self.settings.get("play_4k", True))}

    def _busy(self) -> list[dict]:
        out, seen = [], set()

        def add(mid, ep, state, progress=None):
            if mid and ep is not None and (mid, ep) not in seen:
                seen.add((mid, ep))
                out.append({"id": mid, "ep": ep, "state": state, "progress": progress})
        for it in self.w.m.items:
            if it.get("job_state") in ("queued", "downloading", "paused"):
                mid, ep = self._episode_of(it.get("pageUrl"))
                p = it.get("progress") or {}
                frac = round(p["done"] / p["total"], 3) if p.get("total") else None
                add(mid, ep, "downloading", frac)
        auto = getattr(self.w, "auto", None)
        if auto is not None:
            for j in auto.jobs.values():
                mid, ep = (j.get("mid"), j.get("ep")) if j.get("mid") else self._episode_of(j["url"])
                add(mid, ep, "chrome")
            for url, *_ in auto.waiting:
                add(*self._episode_of(url), "line")
            for url, mid, ep in getattr(self, "_resolving", []):
                add(mid, ep, "line")
        return out

    def status(self) -> dict:
        auto = getattr(self.w, "auto", None)
        if auto is None:
            return {"auto": False}
        server = getattr(self.w.m, "server", None)
        seen = getattr(server, "extension_seen", 0) if server else 0
        return {
            "auto": True,
            "paused": auto.paused(),
            "chromeSeenAgo": round(time.time() - seen) if seen else None,
            "inChrome": [{"label": j["label"], "id": j.get("mid"), "ep": j.get("ep"),
                          "since": round(j["start"])} for j in auto.jobs.values()],
            "line": [dict(zip(("id", "ep"), self._episode_of(w[0])), label=w[1] or w[0]) for w in auto.waiting],
            "history": [{"time": round(h["time"]), "label": h["label"], "text": h["text"], "ok": h["ok"]}
                        for h in auto.history[:30]],
            "busy": self._busy(),
        }

    def download(self, body: dict) -> dict:
        """Episodes asked for by the phone -> the auto-download line (skips ones on the PC / not out yet)."""
        from anilist import title_of
        try:
            mid = int(body.get("id"))
        except (TypeError, ValueError):
            return {"ok": False, "message": "No AniList id."}
        lib, auto = self.w.lib, getattr(self.w, "auto", None)
        if auto is None:
            return {"ok": False, "message": "Auto-download isn't available in this version."}
        media = lib.media_for(mid)
        if body.get("season"):
            total = media.get("episodes") or ((media.get("nextAiringEpisode") or {}).get("episode") or 1) - 1
            seen = (getattr(lib, "entries", {}).get(mid) or {}).get("progress") or 0   # watched ones aren't fetched again
            eps = list(range(seen + 1, min(int(total or 0), 500) + 1))
            if not eps and total:
                return {"ok": True, "message": f"Every episode out is watched already (up to {seen})."}
        else:
            eps = sorted({int(e) for e in body.get("episodes") or [] if isinstance(e, int) and 0 < e < 5000})
        if not eps:
            return {"ok": False, "message": "No episodes to download (the PC doesn't know how many there are)."}
        have = lib.downloaded(self.w.m.items).get(mid, {})
        busy = {(b["id"], b["ep"]) for b in self._busy()}
        on_pc = [e for e in eps if e in have]
        waiting = [e for e in eps if e not in have and (mid, e) in busy]
        not_out = [e for e in eps if e not in have and (mid, e) not in busy and lib.not_out(mid, e)]
        todo = [e for e in eps if e not in on_pc and e not in waiting and e not in not_out]
        name = (body.get("title") or "")[:200] or title_of(media) if media else (body.get("title") or f"#{mid}")
        self._resolving = getattr(self, "_resolving", [])
        for ep in todo:
            label = f"{name} episode {ep}"
            entry = ("", mid, ep)
            self._resolving.append(entry)

            def got(url, message, label=label, entry=entry):
                if entry in self._resolving:
                    self._resolving.remove(entry)
                if "/episode/" not in (url or ""):
                    auto._record(label, "asked by the phone - no exact aniplus page yet (open the show on "
                                        "aniplus once)", False)
                    return
                m = re.search(r"/episode/(\d+)", url)
                if m:   # (One Piece's onepiece-nakama.com pages say their episode themselves)
                    self._pages[m.group(1)] = (mid, entry[2])
                auto.try_now(url, label)
            lib.watch_link(mid, ep, got)
        parts = []
        if todo:
            parts.append(f"{len(todo)} episode{'s' if len(todo) != 1 else ''} into the PC's download line")
        if on_pc:
            parts.append(f"{len(on_pc)} already on the PC")
        if waiting:
            parts.append(f"{len(waiting)} already in the line")
        if not_out:
            parts.append(f"{len(not_out)} not out yet")
        msg = (", ".join(parts) or "Nothing to do") + "."
        if todo:
            self.w.status(f"Phone: {name} - {msg}")
        return {"ok": True, "asked": todo, "onPc": on_pc, "waiting": waiting, "notOut": not_out,
                "message": msg[0].upper() + msg[1:]}

    def _same_file_keys(self, f: str) -> list[str]:
        """Every spelling of this file's path the PC keeps positions under (the On this PC scan writes
        forward slashes + backslashes, downloads only backslashes): all of them, `f` first."""
        norm = lambda x: os.path.normcase(os.path.normpath(x))  # noqa: E731
        lib, want = self.w.lib, norm(f)
        keys = [f]
        pool = list(lib.local_progress) + list(lib.resume) + [x.get("path") for x in getattr(lib, "local_files", [])
                                                               if isinstance(x, dict) and x.get("path")]
        for k in pool:
            if k not in keys and norm(k) == want:
                keys.append(k)
        return keys

    def position(self, mid: int, ep: int) -> dict:
        """Where the episode's file was stopped last, on any device (the later one wins)."""
        f = self.file_for(mid, ep)
        if not f:
            return {"pos": 0, "dur": 0, "updated": 0, "watched": False}
        lib = self.w.lib
        keys = self._same_file_keys(f)
        f = max(keys, key=lambda k: ((lib.local_progress.get(k) or {}).get("updated") or 0, k in lib.resume))
        p = lib.local_progress.get(f) or {}
        pos = lib.progress_of(f).get("pos") or 0
        return {"pos": round(float(pos), 1), "dur": round(float(p.get("dur") or 0), 1),
                "updated": round(float(p.get("updated") or 0)), "watched": bool(p.get("watched"))}

    def set_position(self, body: dict) -> dict:
        """The phone played this episode's file up to `pos`: the PC resumes there too (Continue watching)."""
        try:
            mid, ep = int(body.get("id")), int(body.get("ep"))
            pos, dur = float(body.get("pos") or 0), float(body.get("dur") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "message": "bad position"}
        f = self.file_for(mid, ep)
        if not f:
            return {"ok": False, "message": "that episode isn't on the PC"}
        lib = self.w.lib
        watched = bool(dur) and pos >= dur * 0.85
        who = [x.strip() for x in str(body.get("who") or "").split("+") if x.strip()]   # TV: "Avi+Dana" = together
        try:
            at = float(body.get("at") or 0) / 1000 or None    # sent later (the PC was away): when it happened
        except (TypeError, ValueError):
            at = None
        if watched and not (lib.local_progress.get(f) or {}).get("watched"):
            try:
                from anilist import title_of
                lib.watch_log.add("anime", title_of(lib.media_for(mid) or {}) or Path(f).stem, None, ep,
                                  "phone / TV", who=who or None, ref=mid, when=at)
            except Exception:   # noqa: BLE001 - the log never stops the position
                pass
        for k in self._same_file_keys(f):   # every spelling of the path: the PC player finds it whichever it uses
            p = lib.local_progress.setdefault(k, {})
            if at and (p.get("updated") or 0) > at:
                continue     # sent late: something newer is known here already (it keeps that spot)
            if p.get("watched") and not watched and pos < (dur or 1) * 0.5:
                p["watched"] = False   # watching it again
            p.update(pos=pos, dur=dur or p.get("dur") or 0, updated=at or time.time(), player="phone")
            if watched:
                p["watched"] = True     # (the phone marks AniList itself)
            if 5 < pos and not watched and (not dur or pos < dur * 0.95):
                lib.resume[k] = round(pos, 1)   # the latest stop wins, also when it is earlier than the PC's
            else:
                lib.resume.pop(k, None)
        if body.get("final") or watched:
            lib.save()
            try:
                lib.listener.library_changed()
            except Exception:   # noqa: BLE001
                pass
        return {"ok": True}

    def clean_list(self) -> list[dict]:
        import clean_space
        return clean_space.scan(self.w.lib, self.w.m.items, clean_space.in_use(self.w))

    def cleaned(self, res: dict) -> bool:
        import clean_space
        clean_space.forget(self.w.lib)
        self.w.status(f"Phone: deleted {res['deleted']} videos ({res['freed'] / 2**30:.1f} GB)")
        return True

    def profiles(self) -> dict:
        nf = getattr(self.w, "netflix", None)
        names = sorted(nf.groups()) if nf is not None else []
        return {"names": [n for n in names if n]}

    def file_for(self, mid: int, ep: int) -> str | None:
        return self.w.lib.downloaded(self.w.m.items).get(mid, {}).get(ep)

    def play_file_for(self, mid: int, ep: int, hz: float = 0, original: bool = False,
                      no_smooth: bool = False, copy: str = "") -> str | None:
        """The file the phone plays: the episode's 4K copy when there is one (like the PC's player).
        no_smooth = the device can't decode 4K at 144 fps (most TVs): never the 4K 144 copy."""
        f = self.file_for(mid, ep)
        if f and copy and not original:
            import upscale
            c = upscale.copies(f).get(copy)
            return str(c) if c else f
        if f and not original and self.w.m.settings.get("play_4k", True):
            import upscale
            c = upscale.pick_copy(f, hz, skip=upscale.SMOOTH if no_smooth else ())
            if c:
                return str(c)
        return f


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    server_version = "VideoCapture-Phone/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    @property
    def link(self) -> PhoneLink:
        return self.server.link

    def _json(self, code: int, body: dict):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if code >= 400:
            self.close_connection = True   # (a refused POST's body was never read)
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _auth(self) -> bool:
        given = None
        h = self.headers.get("Authorization") or ""
        if h.lower().startswith("bearer "):
            given = h[7:].strip()
        if not given:
            given = (parse_qs(urlparse(self.path).query).get("t") or [None])[0]
        ok = self.link.allowed(self.client_address[0], given)
        if ok is None:
            self._json(429, {"error": "too many wrong codes - wait 10 minutes"})
            return False
        if not ok:
            self._json(401, {"error": "wrong or missing pairing code (scan the QR code in the PC's Settings → Phone)"})
            return False
        self.link.last_seen = time.time()
        self.link.last_phone = self.client_address[0]
        return True

    def _ui(self, fn):
        try:
            return self.link.ui.run(fn)
        except TimeoutError:
            self._json(503, {"error": "the PC app is busy, try again"})
        except Exception as e:   # noqa: BLE001
            self._json(500, {"error": str(e)[:200]})
        return None

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/ping":   # no code: a TV looking for the PC on its network
            return self._json(200, {"app": "video-capture", "name": socket.gethostname()})
        m = re.fullmatch(r"/api/pair/([A-Za-z0-9_-]{8,40})", path)
        if m:
            r = self._ui(lambda: self.link.pair_state(m.group(1)))
            return r is not None and self._json(200, r)
        if not self._auth():
            return
        if path == "/api/anilist":
            r = self._ui(self.link.anilist)
            if r is None:
                return
            return self._json(200, r) if r else self._json(404, {"error": "the PC isn't signed in to AniList"})
        if path == "/api/hello":
            return self._json(200, self.link.hello())
        if path == "/api/downloaded":
            r = self._ui(self.link.downloaded)
            return r is not None and self._json(200, r)
        if path == "/api/clean":
            xs = self._ui(self.link.clean_list)
            if xs is None:
                return
            import clean_space
            return self._json(200, {"drives": clean_space.drives(xs), "items": [
                {k: x[k] for k in ("id", "show", "label", "watched", "size", "busy", "orphan")} |
                {"at": int(x["at"]), "copies": sum(x["copies"].values())} for x in xs]})
        if path == "/api/profiles":    # the TV's "Who's watching?": the household (Netflix profiles, joined)
            r = self._ui(self.link.profiles)
            return r is not None and self._json(200, r)
        if path == "/api/status":
            r = self._ui(self.link.status)
            return r is not None and self._json(200, r)
        m = re.fullmatch(r"/api/link/(\d+)/(\d+)", path)
        if m:
            return self._link(int(m.group(1)), int(m.group(2)))
        m = re.fullmatch(r"/api/intro/(\d+)/(\d+)", path)
        if m:
            mid, ep = int(m.group(1)), int(m.group(2))
            try:
                length = float((parse_qs(urlparse(self.path).query).get("len") or ["0"])[0])
            except ValueError:
                length = 0.0
            mal = self._ui(lambda: self.link.w.lib.media_for(mid).get("idMal") or 0)
            if mal is None:
                return
            segs = []
            if mal:
                import intros
                segs = intros.anime(int(mal), ep, length)   # network: on this server thread, not the UI
            return self._json(200, {"segments": segs, "mal": mal})
        m = re.fullmatch(r"/api/position/(\d+)/(\d+)", path)
        if m:
            mid, ep = int(m.group(1)), int(m.group(2))
            r = self._ui(lambda: self.link.position(mid, ep))
            return r is not None and self._json(200, r)
        m = re.fullmatch(r"/api/file/(\d+)/(\d+)", path)
        if m:
            mid, ep = int(m.group(1)), int(m.group(2))
            q = parse_qs(urlparse(self.path).query)
            try:
                hz = float((q.get("hz") or ["0"])[0])
            except ValueError:
                hz = 0.0
            orig = (q.get("original") or ["0"])[0] == "1"
            no144 = (q.get("smooth") or ["1"])[0] == "0"
            copy = (q.get("copy") or [""])[0]   # the player picked one: original / fast / best / smooth
            f = self._ui(lambda: self.link.play_file_for(mid, ep, hz, orig or copy == "original", no144, copy) or "")
            if f is None:
                return
            if not f or not os.path.isfile(f):
                return self._json(404, {"error": "that episode isn't on the PC"})
            return self._send_file(f)
        self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/pair":   # no code yet: that's what pairing gets
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                body = json.loads(self.rfile.read(length) or b"{}") if length > 0 else {}
            except (ValueError, UnicodeDecodeError):
                body = {}
            ip = self.client_address[0]
            r = self._ui(lambda: self.link.pair_request(ip, str((body or {}).get("device") or "")))
            if r is None:
                return
            return self._json(429 if "error" in r else 200, r)
        if not self._auth():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return self._json(400, {"error": "bad length"})
        try:
            body = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._json(400, {"error": "bad json"})
        if path == "/api/position" and isinstance(body, dict):
            r = self._ui(lambda: self.link.set_position(body))
            return r is not None and self._json(200 if r.get("ok") else 400, r)
        if path == "/api/clean" and isinstance(body, dict):
            ids, what = body.get("ids"), body.get("what") or "all"
            if not isinstance(ids, list) or not ids or what not in ("all", "copies"):
                return self._json(400, {"ok": False, "message": "nothing chosen"})
            xs = self._ui(self.link.clean_list)
            if xs is None:
                return
            import clean_space
            ids = {str(i) for i in ids}       # only videos of the app's own list, never a path from outside
            res = clean_space.delete([x for x in xs if x["id"] in ids], what, body.get("forever") is True)
            if self._ui(lambda: self.link.cleaned(res)) is None:
                return
            return self._json(200, {"ok": True, **res})
        if path == "/api/torrent" and isinstance(body, dict):    # a link from the phone / TV: the PC checks and downloads
            import torrents
            try:
                src = torrents.resolve(str(body.get("link") or "")[:4000])
            except Exception as e:   # noqa: BLE001 - refused, or the source doesn't answer
                return self._json(400, {"ok": False, "error": str(e)[:300], "message": str(e)[:300]})
            r = self._ui(lambda: {"ok": True, "message": torrents.add(self.link.w.m, src)})
            return r is not None and self._json(200, r)
        if path == "/api/download" and isinstance(body, dict):
            r = self._ui(lambda: self.link.download(body))
            return r is not None and self._json(200 if r.get("ok") else 400, r)
        self._json(404, {"error": "not found"})

    def _link(self, mid: int, ep: int):
        """Library.watch_link answers through a callback (it may read aniplus pages first): wait ≤ 20 s."""
        got, done = {}, threading.Event()

        def start():
            def cb(url, message):
                got.update(url=url or "", message=message or "")
                done.set()
            msg = self.link.w.lib.not_out(mid, ep)
            if msg:
                cb("", msg)
            else:
                self.link.w.lib.watch_link(mid, ep, cb)
            return True
        if self._ui(start) is None:
            return
        if not done.wait(20):
            return self._json(504, {"error": "aniplus didn't answer in time"})
        url = got["url"]
        return self._json(200, {"url": url, "exact": "/episode/" in url, "message": got["message"]})

    def _send_file(self, f: str):
        st = os.stat(f)
        size = st.st_size
        etag = f'"{size:x}-{int(st.st_mtime):x}-{len(Path(f).name)}"'
        rng = parse_range(self.headers.get("Range"), size)
        if rng and self.headers.get("If-Range") and self.headers.get("If-Range") != etag:
            rng = None   # another file than the one being resumed (e.g. its 4K copy is ready now): send it whole
        if rng == (-1, -1):
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        first, last = rng or (0, size - 1)
        length = max(0, last - first + 1)
        ctype = mimetypes.guess_type(f)[0] or ("video/x-matroska" if f.lower().endswith(".mkv") else
                                                "application/octet-stream")
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Content-Length", str(length))
        if rng:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.send_header("Content-Disposition", "inline; filename*=UTF-8''" + quote(Path(f).name))
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(f, "rb") as fh:
                fh.seek(first)
                left = length
                while left > 0:
                    chunk = fh.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, OSError):
            pass   # the phone seeked / closed the player


# ====================================================================== Settings → Phone
def settings_card(link: PhoneLink):
    """The "Phone (Anime Tracker)" card in Settings: switch, QR code, addresses, Tailscale steps."""
    from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
    from PySide6.QtWidgets import (QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton,
                                   QVBoxLayout)
    import qr

    card = QFrame()
    card.setObjectName("card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(8)
    title = QLabel("Phone (Anime Tracker app)")
    title.setObjectName("sectionTitle")
    lay.addWidget(title)

    def muted(text):
        lab = QLabel(text)
        lab.setObjectName("muted")
        lab.setWordWrap(True)
        lab.setTextFormat(Qt.RichText)
        lab.setTextInteractionFlags(Qt.TextBrowserInteraction)
        lab.setOpenExternalLinks(True)
        return lab
    lay.addWidget(muted("The phone app shows which episodes are on this PC (⬇), asks this PC to download "
                        "episodes or whole seasons (auto-download, best free server), plays files from this PC, "
                        "and tells you when they are ready. No cloud database: this PC is the server - it "
                        "only answers when the phone asks (a few MB of memory, no CPU while idle)."))
    on = QCheckBox("Let the Anime Tracker phone app connect to this PC")
    on.setChecked(link.enabled)
    lay.addWidget(on)
    state = muted("")
    lay.addWidget(state)
    pub_row = QHBoxLayout()
    pub = muted("")
    pub.setStyleSheet("color: #e5a54b;")
    pub_btn = QPushButton("Make it Private…")
    pub_btn.setToolTip("Opens Windows' Wi-Fi settings: pick this network → Network profile type → Private")
    pub_row.addWidget(pub, 1)
    pub_row.addWidget(pub_btn)
    pub_box = QFrame()
    pub_box.setLayout(pub_row)
    lay.addWidget(pub_box)

    def open_network_settings():
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl("ms-settings:network-wifi"))
        _public_cache.pop("t", None)
    pub_btn.clicked.connect(open_network_settings)
    row = QHBoxLayout()
    pic = QLabel()
    pic.setFixedSize(236, 236)
    pic.setStyleSheet("background: white; border-radius: 6px;")
    pic.setAlignment(Qt.AlignCenter)
    row.addWidget(pic)
    info = QVBoxLayout()
    details = muted("")
    info.addWidget(details)
    btns = QHBoxLayout()
    copy = QPushButton("Copy pairing link")
    renew = QPushButton("New code")
    renew.setToolTip("Makes a new pairing code: phones paired with the old one have to scan again")
    btns.addWidget(copy)
    btns.addWidget(renew)
    btns.addStretch()
    info.addLayout(btns)
    info.addStretch()
    row.addLayout(info, 1)
    box = QFrame()
    box.setLayout(row)
    lay.addWidget(box)
    lay.addWidget(muted(
        "<b>Away from home (free, no port forwarding, no cloud):</b> install "
        "<a href='https://tailscale.com/download'>Tailscale</a> on this PC and on the phone (Play Store), sign "
        "in to both with the same account (free personal plan). The PC gets an address like "
        "<b>100.x.y.z</b> - it appears above once Tailscale runs; scan the code again so the phone knows it. "
        "Keep Tailscale on in the phone's VPN switch. The phone tries the home address first, then Tailscale."
        "<br><b>Windows Firewall:</b> when Windows asks, allow Video Capture on <b>private</b> networks, and mark "
        "your home Wi-Fi as Private in Windows (a Public network blocks the TV / phone) "
        "(and public too if the phone can't connect through Tailscale). The pairing code protects every request; "
        "at home the files travel unencrypted over your Wi-Fi, through Tailscale they are encrypted."))

    def draw():
        running = link.running
        if link.enabled and running:
            seen = (f" · phone last connected {time.strftime('%H:%M', time.localtime(link.last_seen))} "
                    f"from {link.last_phone}") if link.last_seen else " · the phone hasn't connected yet"
            state.setText(f"<b>On</b> - listening on port {link.port}{seen}")
        elif link.enabled:
            state.setText(f"<b>Not running:</b> {link.error or 'starting…'}")
        else:
            state.setText("Off - the phone can't reach this PC.")
        box.setVisible(link.enabled)
        pubs = _public_cache.get("v", []) if link.enabled else []
        pub_box.setVisible(bool(pubs))
        if pubs:
            pub.setText(f"<b>⚠ \"{', '.join(pubs)}\" is a Public network for Windows</b> - Windows Firewall blocks "
                        "the TV / phone on it (they can still come in through Tailscale). On your home network: "
                        "set it to <b>Private</b> once.")
        if not link.enabled:
            return
        ips = addresses()
        lines = []
        for ip in ips:
            kind = "Tailscale (away from home)" if is_tailscale(ip) else "home network"
            lines.append(f"<b>{ip}</b> - {kind}")
        if not any(is_tailscale(ip) for ip in ips):
            lines.append("<i>no Tailscale address (see below)</i>")
        details.setText("Scan this with the phone's camera (or Anime Tracker → Settings → PC link → Scan).<br>"
                        "Or type it in:<br>Address: " + "<br>".join(lines) +
                        f"<br>Port: <b>{link.port}</b><br>Code: <b>{link.token}</b>")
        m = qr.matrix(link.link())
        n = len(m) + 8
        img = QImage(n, n, QImage.Format_RGB32)
        img.fill(QColor("white"))
        p = QPainter(img)
        for y, r in enumerate(m):
            for x, v in enumerate(r):
                if v:
                    p.fillRect(x + 4, y + 4, 1, 1, QColor("black"))
        p.end()
        pic.setPixmap(QPixmap.fromImage(img).scaled(228, 228, Qt.KeepAspectRatio, Qt.FastTransformation))

    on.toggled.connect(lambda v: (link.set_enabled(v), draw()))
    copy.clicked.connect(lambda: QApplication.clipboard().setText(link.link()))
    renew.clicked.connect(lambda: (link.new_token(), draw()))
    draw()

    def look():      # Windows takes a second or more to answer: the Settings window doesn't wait for it
        before = _public_cache.get("v", [])
        if public_networks() != before:
            try:
                link.ui.run(lambda: isValid(card) and draw())
            except Exception:  # noqa: BLE001 - Settings closed meanwhile
                pass
    if link.enabled:
        threading.Thread(target=look, daemon=True).start()
    return card
