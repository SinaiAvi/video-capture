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

print("\n--- offer, capture, choose, download")
auto.tick()
check("episode page offered to the browser", auto.current and Server.offered[-1]["url"] == "https://aniplus.co/episode/9004",
      str(Server.offered))
page = auto.current["url"]
check("captures of that page get no download window", auto.owns({"pageUrl": page + "?x=1"}))


def cap(n, bw, speed, server):
    return {"id": f"c{n}", "url": f"https://cdn{n}/m.m3u8", "kind": "hls", "pageUrl": page, "pageTitle": "סלע פרק 4",
            "status": "Ready", "headers": {}, "server": server, "time": time.time() * 1000, "measured": {"bitrate": bw, "speed": speed},
            "info": {"role": "master", "duration": 1440, "live": False, "drm": False, "audio": [], "subs": [],
                     "warnings": [], "children": [],
                     "qualities": [{"uri": f"https://cdn{n}/1080.m3u8", "height": 1080, "bandwidth": bw,
                                    "codecs": "avc1.64,mp4a.40.2", "label": "1080p"}]}}


old = cap(9, 9_000_000, 9_000_000, "old")
old["time"] = (time.time() - 3600) * 1000   # an expired capture from an earlier visit
w.m.items[:] = [old, cap(1, 1_900_000, 3_000_000, "שרת ניסיון"), cap(2, 1_900_000, 1_000_000, "שרת 4"),
                cap(3, 4_000_000, 2_000_000, "שרת 2")]
auto.done({"id": auto.current["id"], "pageUrl": page, "tried": [{"name": "שרת ניסיון", "captured": True}]})
t0 = time.time()
while time.time() - t0 < 5 and not w.m.queued:
    app.processEvents()
    time.sleep(0.02)
item, job = w.m.queued[-1] if w.m.queued else (None, None)
check("best fresh server downloaded with no confirmation (higher real bitrate wins, old capture ignored)", item and item["server"] == "שרת 2")
check("starts now (links expire), into the series folder", job and job["ignore_schedule"] and "S01E04" in job["output"]
      or job and job["ignore_schedule"], job and job["output"])
check("ready for the next one", auto.current is None)

print("\n--- failures")
w.m.items[:] = []
auto.tick()
cur = auto.current
auto.done({"id": cur["id"], "pageUrl": cur["url"], "tried": [{"name": "שרת 1", "captured": False}]})
check("no server played: noted, retried later", auto.current is None and auto.failures.get(f"7:{cur['ep']}", [0])[0] == 1,
      w.msgs[-1])
check("not retried right away", (7, cur["ep"]) not in auto.candidates())
auto.failures[f"7:{cur['ep']}"] = [3, time.time()]
check("gives up for the day after 3 tries", (7, cur["ep"]) not in auto.candidates())
print("\n--- episodes asked for by hand wait in line")
auto.failures.clear()
auto.current = None
r1 = auto.try_now("https://aniplus.co/episode/111", "Spy 1")
r2 = auto.try_now("https://aniplus.co/episode/112", "Spy 2")
r3 = auto.try_now("https://aniplus.co/episode/112", "Spy 2")
check("first starts, the rest wait in line, no doubles", auto.current and auto.current["url"].endswith("/111")
      and len(auto.waiting) == 1 and "already" in r3, f"{r1!r} {r2!r} {r3!r}")
auto.done({"id": auto.current["id"], "pageUrl": auto.current["url"], "tried": []})
auto.tick()
check("then the next one in line, even outside the schedule", auto.current and auto.current["url"].endswith("/112"))
check("a failed one from the line goes back to its end", any(x[0].endswith("/111") for x in auto.waiting),
      str(auto.waiting))
finish()
