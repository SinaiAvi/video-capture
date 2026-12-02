"""Phone link (phone_link.py): pairing code, downloaded list, download requests, file streaming with ranges,
QR code (offline; its own port 19615)."""
import json
import os
import threading
import time
import urllib.error
import urllib.request

from helpers import WORK, check, finish

from PySide6.QtWidgets import QApplication

app = QApplication([])

import phone_link  # noqa: E402
import qr  # noqa: E402

DIR = WORK / "phone"
DIR.mkdir(parents=True, exist_ok=True)
VIDEO = DIR / "Rock S01E02.mp4"
VIDEO.write_bytes(bytes(range(256)) * 4000)   # 1 024 000 bytes
PORT = 19615


class Lib:
    episode_ids = {"9002": [7, 2], "9005": [7, 5]}
    asked = []
    local_progress, resume, saved = {}, {}, 0

    def downloaded(self, items):
        return {7: {2: str(VIDEO)}, 8: {1: str(DIR / "gone.mp4")}}

    def progress_of(self, path):
        p = dict(self.local_progress.get(path) or {})
        if self.resume.get(path, 0) > p.get("pos", 0):
            p["pos"] = self.resume[path]
        return p

    def save(self):
        self.saved += 1

    class listener:
        @staticmethod
        def library_changed():
            pass

    def media_for(self, mid):
        return {7: {"id": 7, "title": {"english": "Rock"}, "episodes": 6}}.get(mid, {})

    def not_out(self, mid, ep):
        return "not yet" if ep == 6 else ""

    def watch_link(self, mid, ep, done, _retry=True):
        self.asked.append((mid, ep))
        done(f"https://aniplus.co/episode/{9000 + ep}" if ep != 4 else "https://aniplus.co/animePage?q=x", "")


class Auto:
    def __init__(self):
        self.jobs, self.waiting, self.history, self.tried = {}, [], [], []

    def try_now(self, url, label=""):
        self.tried.append((url, label))
        self.waiting.append((url, label, False, 0))
        return "Added"

    def _record(self, label, text, ok):
        self.history.insert(0, {"time": time.time(), "label": label, "text": text, "ok": ok})

    def paused(self):
        return False


class M:
    def __init__(self):
        self.settings, self.items, self.saved = {}, [], 0
        self.items = [{"pageUrl": "https://aniplus.co/episode/9005", "job_state": "downloading",
                       "progress": {"done": 50, "total": 200}}]

    def save_settings(self):
        self.saved += 1


class W:
    def __init__(self):
        self.lib, self.m, self.auto, self.msgs = Lib(), M(), Auto(), []

    def status(self, t):
        self.msgs.append(t)


w = W()
link = phone_link.PhoneLink(w, port=PORT)


def call(path, token=None, method="GET", body=None, headers=None):
    """Request from a thread while this (UI) thread runs Qt events, like in the app."""
    out = {}

    def go():
        h = dict(headers or {})
        if token:
            h["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        if data:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                out.update(code=r.status, headers=dict(r.headers), body=r.read())
        except urllib.error.HTTPError as e:
            out.update(code=e.code, headers=dict(e.headers), body=e.read())
        except Exception as e:   # noqa: BLE001
            out.update(code=0, body=str(e).encode())
    t = threading.Thread(target=go)
    t.start()
    while t.is_alive():
        app.processEvents()
        time.sleep(0.005)
    return out


def js(r):
    return json.loads(r["body"] or b"{}")


print("\n--- pairing code, switch")
tok = link.token
check("pairing code made once, 16 easy characters", len(tok) == 16 and all(c in phone_link.TOKEN_CHARS for c in tok)
      and link.token == tok and w.m.saved == 1)
check("off by default: no server", not link.enabled and not link.running)
link.set_enabled(True)
check("switched on: server runs", link.running and w.m.settings["phone_link"] is True, link.error)
pl = link.link()
check("pairing link: scheme, port, hosts, code", pl.startswith("animetracker://pc-link?") and f"&p={PORT}" in pl
      and f"&t={tok}" in pl and "&h=" in pl, pl)
ips = phone_link.addresses()
check("addresses: no loopback", all(not ip.startswith("127.") for ip in ips), str(ips))
check("Tailscale range recognised", phone_link.is_tailscale("100.101.1.2") and not phone_link.is_tailscale("192.168.1.2")
      and not phone_link.is_tailscale("100.200.1.1"))

print("\n--- every request needs the code")
check("no code -> 401", call("/api/hello")["code"] == 401)
check("wrong code -> 401", call("/api/hello", "wrongwrongwrong1")["code"] == 401)
r = call("/api/hello", tok)
check("right code -> hello", r["code"] == 200 and js(r)["app"] == "video-capture" and js(r)["api"] == 1)
check("code in ?t= works too (player links)", call(f"/api/hello?t={tok}")["code"] == 200)
check("phone last seen noted", time.time() - link.last_seen < 5 and link.last_phone == "127.0.0.1")

print("\n--- downloaded episodes")
r = js(call("/api/downloaded", tok))
check("episodes on the PC by AniList id, with size", r["shows"] == {"7": {"2": {"size": 1024000, "name": VIDEO.name}}},
      str(r["shows"]))
check("missing files are left out", "8" not in r["shows"])
check("downloading now: by exact episode page, with progress",
      {"id": 7, "ep": 5, "state": "downloading", "progress": 0.25} in r["busy"], str(r["busy"]))

print("\n--- download on PC")
r = call("/api/download", tok, "POST", {"id": 7, "episodes": [2, 3, 4, 5, 6]})
b = js(r)
check("asks for exactly the missing, aired, not busy episodes", r["code"] == 200 and b["asked"] == [3, 4], str(b))
check("on PC / in line / not out reported", b["onPc"] == [2] and b["waiting"] == [5] and b["notOut"] == [6])
check("resolved to the exact aniplus page and put in the auto line",
      w.auto.tried == [("https://aniplus.co/episode/9003", "Rock episode 3")], str(w.auto.tried))
check("no exact page -> noted in the auto-download history, not opened",
      w.auto.history and "no exact aniplus page" in w.auto.history[0]["text"])
check("the PC shows what the phone asked", any("Phone: Rock" in m for m in w.msgs), str(w.msgs))
b = js(call("/api/downloaded", tok))
check("asked episode shows as 'line' for the phone", {"id": 7, "ep": 3, "state": "line", "progress": None} in b["busy"],
      str(b["busy"]))
w.lib.asked.clear()
w.auto.waiting.clear()
b = js(call("/api/download", tok, "POST", {"id": 7, "season": True}))
check("whole season: every aired episode not on the PC", b["asked"] == [1, 3, 4] and b["notOut"] == [6], str(b))
w.lib.entries = {7: {"progress": 3}}
w.lib.asked.clear()
w.auto.waiting.clear()
b2 = js(call("/api/download", tok, "POST", {"id": 7, "season": True}))
check("whole season skips the episodes you watched (progress 3 -> only 4)", b2.get("asked") == [4], str(b2))
w.lib.entries = {}
w.lib.asked.clear()
w.auto.waiting.clear()
js(call("/api/download", tok, "POST", {"id": 7, "season": True}))
check("bad request -> 400", call("/api/download", tok, "POST", {"id": "x"})["code"] == 400)
s = js(call("/api/status", tok))
check("status: line, history, paused", s["auto"] and len(s["line"]) == 2 and s["line"][0]["ep"] in (1, 3)
      and s["paused"] is False and isinstance(s["history"], list), str(s)[:300])

print("\n--- play from the PC (ranges)")
r = call("/api/file/7/2", tok)
check("whole file", r["code"] == 200 and len(r["body"]) == 1024000 and r["headers"].get("Accept-Ranges") == "bytes"
      and r["headers"].get("Content-Type") == "video/mp4")
r = call("/api/file/7/2", tok, headers={"Range": "bytes=1000-1999"})
check("range a-b -> 206", r["code"] == 206 and r["body"] == VIDEO.read_bytes()[1000:2000]
      and r["headers"].get("Content-Range") == "bytes 1000-1999/1024000", str(r["headers"].get("Content-Range")))
r = call("/api/file/7/2", tok, headers={"Range": "bytes=1023990-"})
check("range a- -> to the end", r["code"] == 206 and len(r["body"]) == 10)
r = call("/api/file/7/2", tok, headers={"Range": "bytes=-5"})
check("range -n -> last n bytes", r["code"] == 206 and r["body"] == VIDEO.read_bytes()[-5:])
check("range past the end -> 416", call("/api/file/7/2", tok, headers={"Range": "bytes=5000000-"})["code"] == 416)
r = call("/api/file/7/2", tok, method="HEAD")
check("HEAD: size, no body", r["code"] == 200 and r["headers"].get("Content-Length") == "1024000" and not r["body"])
check("episode not on the PC -> 404", call("/api/file/7/3", tok)["code"] == 404)
check("file that vanished -> 404", call("/api/file/8/1", tok)["code"] == 404)
check("no code -> no file", call("/api/file/7/2")["code"] == 401)
check("parse_range edge cases", phone_link.parse_range(None, 10) is None and phone_link.parse_range("bytes=2-", 10)
      == (2, 9) and phone_link.parse_range("bytes=0-99", 10) == (0, 9) and phone_link.parse_range("bytes=x", 10)
      == (-1, -1) and phone_link.parse_range("bytes=-0", 10) == (-1, -1))

print("\n--- the 4K copy is what the phone plays")
K4 = DIR / "4K" / "Rock S01E02 [4K Anime4K].mkv"
K4.parent.mkdir(exist_ok=True)
K4.write_bytes(b"4K" * 5000)
SM = DIR / "4K" / "Rock S01E02 [4K 144].mkv"
SM.write_bytes(b"SM" * 3000)
r = call("/api/file/7/2", tok)
check("4K copy sent instead of the episode (60 Hz phone: not the 144 one)", r["code"] == 200
      and r["body"] == K4.read_bytes(), len(r["body"]))
r = call("/api/file/7/2?hz=120", tok)
check("120 Hz phone: the smooth 4K 144 copy", r["body"] == SM.read_bytes(), len(r["body"]))
r = call("/api/file/7/2?hz=120&original=1", tok)
check("?original=1 -> the episode's own file (phone can't decode the 4K one)", r["body"] == VIDEO.read_bytes())
tag = call("/api/file/7/2", tok)["headers"].get("ETag")
r = call("/api/file/7/2", tok, headers={"Range": "bytes=10-", "If-Range": tag})
check("resume of the same file -> 206 with the rest", tag and r["code"] == 206 and r["body"] == K4.read_bytes()[10:])
r = call("/api/file/7/2", tok, headers={"Range": "bytes=10-", "If-Range": '"other-file"'})
check("resume of another file (copy made meanwhile) -> 200 whole, never mixed", r["code"] == 200
      and r["body"] == K4.read_bytes())
d = js(call("/api/downloaded", tok))
check("episode list says which 4K copies exist (player's version menu)", d["shows"]["7"]["2"].get("copies")
      == {"fast": 10000, "smooth": 6000} and d.get("play4k") is True, d["shows"]["7"]["2"])
check("?copy=smooth / fast / original -> exactly that file", call("/api/file/7/2?copy=smooth", tok)["body"]
      == SM.read_bytes() and call("/api/file/7/2?hz=120&copy=fast", tok)["body"] == K4.read_bytes()
      and call("/api/file/7/2?copy=original", tok)["body"] == VIDEO.read_bytes())
check("?copy= a copy that isn't there -> the original", call("/api/file/7/2?copy=best", tok)["body"] == VIDEO.read_bytes())
w.m.settings["play_4k"] = False
check("setting off -> the original", call("/api/file/7/2", tok)["body"] == VIDEO.read_bytes())
w.m.settings.pop("play_4k")
import shutil  # noqa: E402
shutil.rmtree(K4.parent)

print("\n--- a TV pairs without the QR code (asks, Allow on the PC), gets AniList from the PC")
r = call("/api/ping")
check("ping without the code: 'this is a Video Capture PC' (nothing else)", r["code"] == 200
      and js(r).get("app") == "video-capture" and set(js(r)) == {"app", "name"}, js(r))
check("everything else still needs the code", call("/api/downloaded")["code"] == 401
      and call("/api/anilist")["code"] == 401)
asked = []
link.ask_pair = lambda device, ip, answer: asked.append((device, ip, answer))
r = call("/api/pair", method="POST", body={"device": "Living room TV"})
rid = js(r).get("request")
check("pair request -> the PC asks 'Allow?'", r["code"] == 200 and rid and asked and asked[0][0] == "Living room TV",
      (js(r), asked))
check("waiting until the PC answers (no link yet)", js(call(f"/api/pair/{rid}")) == {"state": "waiting"})
asked[0][2](True)
r = js(call(f"/api/pair/{rid}"))
check("allowed -> the same link the QR code holds (with the code)", r.get("state") == "ok"
      and r.get("link", "").startswith("animetracker://pc-link?") and f"&t={tok}" in r["link"], r)
check("the link is handed over only once", js(call(f"/api/pair/{rid}")) == {"state": "expired"})
call("/api/pair", method="POST", body={"device": "Kid's TV"})
rid2 = js(call("/api/pair", method="POST", body={"device": "Kid's TV"})).get("request")
asked[-1][2](False)
check("don't allow -> denied, no link", js(call(f"/api/pair/{rid2}")) == {"state": "denied"})
check("unknown request -> expired", js(call("/api/pair/abcdefghijkl")) == {"state": "expired"})
for _ in range(5):
    r = call("/api/pair", method="POST", body={"device": "spam"})
check("too many pairing requests from one address -> 429", r["code"] == 429, r["code"])
link._pair_tries.clear()
check("PC not signed in to AniList -> 404", call("/api/anilist", tok)["code"] == 404)
Lib.token, Lib.user = "anilist-token-x", {"id": 5, "name": "me"}
r = js(call("/api/anilist", tok))
check("AniList sign-in handed to a linked device", r == {"token": "anilist-token-x", "user": {"id": 5, "name": "me"}}, r)
r = call("/api/file/7/2?hz=120&smooth=0", tok)
check("?smooth=0 (a TV that can't decode 4K 144) still plays", r["code"] == 200)

print("\n--- resume position shared with the phone")
V = str(VIDEO)
w.lib.local_progress[V] = {"pos": 480.0, "dur": 1400.0, "updated": 1000, "player": "VLC"}
w.lib.resume[V] = 480.0
r = js(call("/api/position/7/2", tok))
check("PC's stop (8 min) is given to the phone", r["pos"] == 480.0 and r["dur"] == 1400.0 and r["updated"] == 1000, str(r))
r = call("/api/position", tok, "POST", {"id": 7, "ep": 2, "pos": 11.0, "dur": 1400.0})
check("phone's later stop at 0:11 wins even though it is earlier in the video", r["code"] == 200
      and w.lib.progress_of(V)["pos"] == 11.0 and w.lib.local_progress[V]["player"] == "phone",
      str(w.lib.progress_of(V)))
check("not saved to disk on every update", w.lib.saved == 0)
call("/api/position", tok, "POST", {"id": 7, "ep": 2, "pos": 300.0, "dur": 1400.0, "final": True})
check("final update saved; PC resumes at 5:00", w.lib.saved == 1 and w.lib.resume[V] == 300.0)
r = js(call("/api/position/7/2", tok))
check("...and the phone reads it back", r["pos"] == 300.0 and r["updated"] > 1000)
call("/api/position", tok, "POST", {"id": 7, "ep": 2, "pos": 1250.0, "dur": 1400.0, "final": True})
check("played to 85%+ on the phone: watched on the PC, no resume", w.lib.local_progress[V]["watched"]
      and V not in w.lib.resume)
check("position of an episode not on the PC -> 400",
      call("/api/position", tok, "POST", {"id": 7, "ep": 9, "pos": 5})["code"] == 400)
check("unknown episode -> position 0", js(call("/api/position/7/9", tok))["pos"] == 0)
# the On this PC scan remembers the same file as 'C:/x\y' while downloads say 'C:\x\y'
other = V.replace("\\", "/", 1)
w.lib.local_progress.clear(); w.lib.resume.clear()
w.lib.local_progress[other] = {"pos": 534.0, "dur": 1430.0, "updated": 2000, "player": "Video Capture player"}
w.lib.resume[other] = 534.0
r = js(call("/api/position/7/2", tok))
check("PC stop found under another spelling of the path", r["pos"] == 534.0 and r["updated"] == 2000, str(r))
call("/api/position", tok, "POST", {"id": 7, "ep": 2, "pos": 60.0, "dur": 1430.0, "final": True})
check("phone stop written under every spelling", w.lib.resume.get(other) == 60.0 and w.lib.resume.get(V) == 60.0,
      str(w.lib.resume))

print("\n--- TV: who's watching, positions sent late")
import watch_log as _wl  # noqa: E402
if (WORK / "phone_watch_log.jsonl").exists():
    (WORK / "phone_watch_log.jsonl").unlink()
w.lib.watch_log = _wl.WatchLog(WORK / "phone_watch_log.jsonl")
w.lib.media_for = lambda mid: {"title": {"english": "Test Show"}}


class _NF:
    def groups(self):
        return {"אבי": ["g1"], "דנה": ["g2", "g3"]}


w.netflix = _NF()
check("the household's names for 'Who's watching?' (Netflix profiles, same-name ones joined)",
      js(call("/api/profiles", tok)) == {"names": ["אבי", "דנה"]})
w.lib.local_progress.clear(); w.lib.resume.clear()
call("/api/position", tok, "POST", {"id": 7, "ep": 2, "pos": 1300.0, "dur": 1400.0, "final": True, "who": "אבי+דנה"})
ev = w.lib.watch_log.events()
check("watched together on the TV: both in the watch log", ev and ev[-1]["who"] == ["אבי", "דנה"]
      and ev[-1]["source"] == "phone / TV", str(ev))
w.lib.local_progress.clear(); w.lib.resume.clear()
w.lib.local_progress[V] = {"pos": 700.0, "dur": 1400.0, "updated": time.time(), "player": "Video Capture player"}
call("/api/position", tok, "POST", {"id": 7, "ep": 2, "pos": 100.0, "dur": 1400.0, "final": True,
                                    "at": int((time.time() - 3600) * 1000)})
check("a position sent late (the PC was away) doesn't replace a newer one from the PC",
      w.lib.local_progress[V]["pos"] == 700.0, str(w.lib.local_progress[V]))
call("/api/position", tok, "POST", {"id": 7, "ep": 2, "pos": 900.0, "dur": 1400.0, "final": True,
                                    "at": int((time.time() + 5) * 1000)})
check("... a late one that is newer does", w.lib.local_progress[V]["pos"] == 900.0)

print("\n--- exact aniplus link, intro times")
r = js(call("/api/link/7/3", tok))
check("exact episode page from the PC", r == {"url": "https://aniplus.co/episode/9003", "exact": True, "message": ""}, str(r))
r = js(call("/api/link/7/4", tok))
check("no exact page -> search, exact false", r["exact"] is False and "animePage" in r["url"], str(r))
r = js(call("/api/link/7/6", tok))
check("not out yet -> message, no url", r["url"] == "" and r["message"] == "not yet", str(r))
import intros  # noqa: E402
intros.anime = lambda mal, ep, length=0: [{"type": "intro", "start": 60.0, "end": 150.0, "length": 1400.0}] \
    if (mal, ep) == (55, 3) else []
w.lib.media_for = lambda mid: {"id": 7, "title": {"english": "Rock"}, "episodes": 6, "idMal": 55} if mid == 7 else {}
r = js(call("/api/intro/7/3?len=1400", tok))
check("intro times by MAL id", r["segments"] == [{"type": "intro", "start": 60.0, "end": 150.0, "length": 1400.0}], str(r))
check("no MAL id -> no times", js(call("/api/intro/8/1", tok))["segments"] == [])

print("\n--- new code, lock-out")
old = tok
new = link.new_token()
check("new code: old one refused, new one works", new != old and call("/api/hello", old)["code"] == 401
      and call("/api/hello", new)["code"] == 200)
for _ in range(phone_link.BAD_LIMIT):
    call("/api/hello", "nope")
check("too many wrong codes -> locked out (even with the right one)", call("/api/hello", new)["code"] == 429)
link._bad.clear()
link.set_enabled(False)
check("switched off: server stopped", not link.running and call("/api/hello", new)["code"] == 0)

print("\n--- QR code")
m = qr.matrix("HELLO")
check("version 1 = 21x21", len(m) == 21 and all(len(r) == 21 for r in m))


def finder_ok(m, x0, y0):
    for dy in range(7):
        for dx in range(7):
            d = max(abs(dx - 3), abs(dy - 3))
            if m[y0 + dy][x0 + dx] != (d != 2):
                return False
    return True


big = qr.matrix(pl)
n = len(big)
check("pairing link fits (version <= 10)", n <= 57 and (n - 17) % 4 == 0, str(n))
check("three finder patterns", all(finder_ok(big, x, y) for x, y in ((0, 0), (n - 7, 0), (0, n - 7))))
check("timing pattern", all(big[6][i] == (i % 2 == 0) for i in range(8, n - 8)))
check("dark module", big[n - 8][8])
check("balanced dark/light", 0.3 < sum(map(sum, big)) / n / n < 0.7)
# fixture for the phone app's test (it decodes this with ZXing and parses the link)
fixture = os.environ.get("VC_QR_FIXTURE")
if fixture:
    sample = phone_link.pair_link("abcdefghjkmnpqrs", ["192.168.1.20", "100.101.102.103"], 9615, "MY-PC")
    open(fixture, "w", encoding="utf-8").write(sample + "\n" + qr.to_text(qr.matrix(sample)) + "\n")
    print("  wrote", fixture)
finish()
