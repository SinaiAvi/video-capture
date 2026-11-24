"""Auto-download: which episodes, schedule, offer to the browser, pick the best server, download (offline)."""
import time
from datetime import datetime

from helpers import WORK, check, finish

from PySide6.QtWidgets import QApplication

app = QApplication([])

import auto_download  # noqa: E402
from library import Library  # noqa: E402

DIR = WORK / "auto"
DIR.mkdir(parents=True, exist_ok=True)
(DIR / "library.json").unlink(missing_ok=True)


class L:
    def __getattr__(self, n):
        return lambda *a, **k: None


lib = Library(DIR, listener=L())
lib.entries = {7: {"status": "CURRENT", "progress": 3, "media": {"id": 7, "title": {"english": "Rock"}, "episodes": 12,
                                                                 "status": "FINISHED", "format": "TV"}}}
URL = "https://aniplus.co/episode/9005"
lib.watch_link = lambda mid, ep, done, _retry=True: done(f"https://aniplus.co/episode/{9000 + ep}", "")


class Server:
    offered = []

    def offer_auto(self, job):
        self.offered.append(job)


class M:
    items, settings, server, queued = [], {"schedule_enabled": False}, Server(), []

    keys = {}

    def key_lookup(self, url):
        return {"keyHex": self.keys.get(url), "headers": {}}

    def queue_download(self, item, job):
        self.queued.append((item, job))
        return True


class W:
    def __init__(self):
        self.lib, self.m, self.msgs = lib, M(), []

    def status(self, t):
        self.msgs.append(t)

    def notify(self, *a):
        pass


w = W()
auto = auto_download.AutoDownloader(w)
print("\n--- which episodes")
check("nothing for shows that aren't switched on", auto.candidates() == [])
lib.set_auto(7, True)
check("switch kept in library.json", 7 in Library(DIR, listener=L()).auto_shows)
check("the next 2 episodes after your progress", auto.candidates() == [(7, 4), (7, 5)], str(auto.candidates()))
w.m.settings["auto_ahead"] = 3
check("'keep N ready' setting", auto.candidates() == [(7, 4), (7, 5), (7, 6)])
w.m.settings["auto_ahead"] = 2

print("\n--- schedule")
now = datetime.now()
w.m.settings.update(schedule_enabled=True, schedule_from=f"{(now.hour + 2) % 24:02d}:00",
                    schedule_to=f"{(now.hour + 3) % 24:02d}:00")
auto.tick()
check("outside the schedule: waits", auto.current is None and not Server.offered)
w.m.settings["schedule_enabled"] = False

print("\n--- offer, capture, choose, download (2 episodes in the browser at once)")
auto.tick()
pages = sorted(j["url"] for j in auto.jobs.values())
check("both next episodes offered at the same time (each in its own window)",
      pages == ["https://aniplus.co/episode/9004", "https://aniplus.co/episode/9005"], str(Server.offered))
p4, p5 = pages
check("captures of those pages get no download window", auto.owns({"pageUrl": p4 + "?x=1"}) and auto.owns({"pageUrl": p5}))


def cap(n, bw, speed, server, page, title):
    return {"id": f"c{n}", "url": f"https://cdn{n}/m.m3u8", "kind": "hls", "pageUrl": page, "pageTitle": title,
            "status": "Ready", "headers": {}, "server": server, "time": time.time() * 1000,
            "measured": {"bitrate": bw, "speed": speed},
            "info": {"role": "master", "duration": 1440, "live": False, "drm": False, "audio": [], "subs": [],
                     "warnings": [], "children": [],
                     "qualities": [{"uri": f"https://cdn{n}/1080.m3u8", "height": 1080, "bandwidth": bw,
                                    "codecs": "avc1.64,mp4a.40.2", "label": "1080p"}]}}


old = cap(9, 9_000_000, 9_000_000, "old", p4, "סלע פרק 4")
old["time"] = (time.time() - 3600) * 1000   # an expired capture from an earlier visit
# both pages captured at the same time; episode 5's server is "better" - it must still never be used for 4
w.m.items[:] = [old, cap(1, 1_900_000, 3_000_000, "שרת ניסיון", p4, "סלע פרק 4"),
                cap(2, 4_000_000, 2_000_000, "שרת 2", p4, "סלע פרק 4"),
                cap(5, 8_000_000, 9_000_000, "שרת ניסיון", p5, "סלע פרק 5")]
j4 = next(j for j in auto.jobs.values() if j["url"] == p4)
j5 = next(j for j in auto.jobs.values() if j["url"] == p5)
auto.done({"id": j5["id"], "pageUrl": p5, "tried": []})
auto.done({"id": j4["id"], "pageUrl": p4, "tried": [{"name": "שרת ניסיון", "captured": True}]})
t0 = time.time()
while time.time() - t0 < 5 and len(w.m.queued) < 2:
    app.processEvents()
    time.sleep(0.02)
got = {it["pageUrl"]: (it, jb) for it, jb in w.m.queued}
check("each episode downloads ITS OWN page's stream (no mix-up)",
      set(got) == {p4, p5} and got[p4][0]["id"] == "c2" and got[p5][0]["id"] == "c5", str([(k, v[0]["id"]) for k, v in got.items()]))
check("best fresh server of each page, old capture ignored", got.get(p4, ({},))[0].get("server") == "שרת 2")
check("each into its own file (episode 4 / 5)", got and "S01E04" in got[p4][1]["output"] and "S01E05" in got[p5][1]["output"],
      str([v[1]["output"] for v in got.values()]))
check("starts now (links expire)", all(v[1]["ignore_schedule"] for v in got.values()))
check("ready for the next ones", not auto.jobs)

print("\n--- failures")
w.m.items[:] = []
w.m.queued.clear()
auto.failures.clear()
auto.tick()
jobs_now = list(auto.jobs.values())
for j in jobs_now:
    auto.done({"id": j["id"], "pageUrl": j["url"], "tried": [{"name": "שרת 1", "captured": False}]})
ep = jobs_now[0]["ep"]
vis = [j for j in auto.jobs.values() if j["visible"]]
check("a stalled minimized page is tried again at once in a small window (Chrome may freeze hidden pages)",
      len(vis) == len(jobs_now) and not auto.failures, str(auto.jobs))
check("... offered as a visible (small, unfocused) window", len(vis) == len(jobs_now) and Server.offered[-1]["visible"])
for j in vis:
    auto.done({"id": j["id"], "pageUrl": j["url"], "tried": [{"name": "שרת 1", "captured": False}]})
check("no server played even then: noted, retried later", not auto.jobs and auto.failures.get(f"7:{ep}", [0])[0] == 1,
      w.msgs[-1])
check("not retried right away", (7, ep) not in auto.candidates())
auto.failures[f"7:{ep}"] = [3, time.time()]
check("gives up for the day after 3 tries", (7, ep) not in auto.candidates())

print("\n--- episodes asked for by hand: a line, 3 at a time")
lib.set_auto(7, False)
auto.failures.clear()
auto.waiting.clear()
for jj in list(auto.jobs.values()):
    auto._finish(jj)
rs = [auto.try_now(f"https://aniplus.co/episode/{n}", f"Spy {n}") for n in range(111, 116)]
again = auto.try_now("https://aniplus.co/episode/112", "Spy 2")
check("3 in the browser at once, the rest wait, no doubles",
      len(auto.jobs) == 3 and len(auto.waiting) == 2 and "already" in again, f"{rs} {again}")
first = auto.current
first["visible"] = True   # (as if already retried in a small window: a real failure)
auto.done({"id": first["id"], "pageUrl": first["url"], "tried": []})
auto.tick()
check("a free place is taken by the next one in line, even outside the schedule",
      len(auto.jobs) == 3 and len(auto.waiting) == 2 and any(j["url"].endswith("/114") for j in auto.jobs.values()))
check("a failed one from the line goes back to its end", any(x[0] == first["url"] for x in auto.waiting),
      str(auto.waiting))
w.m.settings["auto_parallel"] = 1
check("'how many at once' setting", auto.parallel() == 1)

print("\n--- encrypted streams: only with the player's key")
for j in list(auto.jobs.values()):
    auto._finish(j)
auto.waiting.clear()
w.m.settings["auto_parallel"] = 3
w.m.queued.clear()
auto.try_now("https://aniplus.co/episode/777", "Enc")
j = auto.current
enc = cap(7, 2_000_000, 3_000_000, "שרת ניסיון", j["url"], "x פרק 7")
enc["measured"]["key"] = "https://k/api/key/1"
w.m.items[:] = [enc]
auto.done({"id": j["id"], "pageUrl": j["url"], "tried": []})
t0 = time.time()
while time.time() - t0 < 3:
    app.processEvents()
    time.sleep(0.02)
check("no key bytes: not downloaded (it would fail with 401), back in the line",
      not w.m.queued and (any(x[0] == j["url"] for x in auto.waiting) or auto._busy_with(j["url"])), str(w.msgs[-3:]))
for jj in list(auto.jobs.values()):
    auto._finish(jj)
w.m.keys["https://k/api/key/1"] = "00" * 16
auto.waiting.clear()
auto.try_now(j["url"], "Enc")
j2 = auto.current
auto.done({"id": j2["id"], "pageUrl": j2["url"], "tried": []})
t0 = time.time()
while time.time() - t0 < 3 and not w.m.queued:
    app.processEvents()
    time.sleep(0.02)
check("with the key: downloaded", len(w.m.queued) == 1)
finish()
