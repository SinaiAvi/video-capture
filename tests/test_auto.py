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

    cancelled = []

    def cancel_auto(self, jid):
        self.cancelled.append(jid)


class M:
    items, settings, server, queued = [], {"schedule_enabled": False}, Server(), []
    settings_file = str(DIR / "settings.json")
    active = {}

    keys = {}

    def save_settings(self):
        pass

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

check("2 pages where no server played in a row: slowed down (2 at once, a gap between pages)",
      auto.refusals == 2 and auto.pace() == (2, 60), f"{auto.refusals} {auto.pace()}")

print("\n--- episodes asked for by hand: a line, 3 at a time")
auto.succeeded()
check("a success: back to full speed", auto.pace() == (3, 0))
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

print("\n--- a paused download whose link expired doesn't block its episode")
for jj in list(auto.jobs.values()):
    auto._finish(jj)
auto.waiting.clear()
auto.failures.clear()
auto.succeeded()
lib.set_auto(7, True)
P4 = "https://aniplus.co/episode/9004"
stuck = {"id": "stuck", "pageUrl": P4, "job_state": "paused", "time": (time.time() - 2 * 3600) * 1000,
         "job": {"output": str(DIR / "x.mkv")}}
w.m.items[:] = [stuck]
lib.episode_url = lambda mid, ep: f"https://aniplus.co/episode/{9000 + ep}"
check("expired (captured 2 h ago): episode 4 is fetched again", (7, 4) in auto.candidates() and not auto._has_download(P4))
stuck["time"] = time.time() * 1000
check("fresh link (just captured): it waits for that download", (7, 4) not in auto.candidates() and auto._has_download(P4))
stuck["time"] = (time.time() - 2 * 3600) * 1000
w.m.active = {"stuck": object()}
check("running right now: waits, however old", auto._has_download(P4))
w.m.active = {}
removed = []
M.remove = lambda self, items: removed.extend(items) or [self.items.remove(i) for i in items]
w.m.queued.clear()
auto.tick()
j = next(x for x in auto.jobs.values() if x["url"] == P4)
w.m.items.append(cap(40, 2_000_000, 3_000_000, "שרת ניסיון", P4, "סלע פרק 4"))
auto.done({"id": j["id"], "pageUrl": P4, "tried": []})
t0 = time.time()
while time.time() - t0 < 3 and not w.m.queued:
    app.processEvents()
    time.sleep(0.02)
check("new download queued, the expired one replaced (its pieces are reused if they fit)",
      len(w.m.queued) == 1 and removed == [stuck] and stuck not in w.m.items, f"{len(w.m.queued)} {removed}")

print("\n--- pacing: aniplus refusing -> slower")
for jj in list(auto.jobs.values()):
    auto._finish(jj)
w.m.items[:] = []
auto.succeeded()
A = {"pageUrl": "https://aniplus.co/episode/1"}
auto.download_finished({"pageUrl": "https://example.com/v"}, "failed", "HTTP 500")
check("other sites don't count", auto.refusals == 0)
auto.download_finished(A, "failed", "segment 12: HTTP 503 Service Unavailable")
auto.download_finished(A, "failed", "video decryption key: HTTP 401 - the site requires…")
check("2 refusals in a row: 2 at once, 1 min between pages", auto.pace() == (2, 60), str(auto.pace()))
auto.download_finished(A, "failed", "HTTP 500")
auto.download_finished(A, "failed", "HTTP 429")
check("4: one at a time, 3 min apart", auto.pace() == (1, 180))
auto.download_finished(A, "failed", "disk full")
check("other errors don't count", auto.refusals == 4)
for _ in range(3):
    auto.download_finished(A, "failed", "HTTP 500")
check("more: 10 min apart", auto.pace() == (1, 600))
check("shown on the Auto-download page", "refused 7 times" in auto.pace_text(), auto.pace_text())
auto.last_offer = time.time()
n = len(Server.offered)
auto.tick()
check("inside the gap: nothing new is opened", len(Server.offered) == n and not auto.jobs)
auto.last_refusal = time.time() - 2 * 3600
check("an hour without refusals: full speed again", auto.pace() == (3, 0))
auto.download_finished(A, "failed", "HTTP 500")
auto.download_finished(A, "done", {})
check("a finished download resets it", auto.refusals == 0)

print("\n--- the season is all here: the next season goes on auto by itself")
lib.entries[8] = {"status": "PLANNING", "progress": 0,
                  "media": {"id": 8, "title": {"english": "Rock 2"}, "episodes": 12, "status": "FINISHED", "format": "TV"}}
real_next, real_dl = lib.next_season, lib.downloaded
lib.next_season = lambda mid: {"id": 8, "label": "Season 2"} if mid == 7 else None
have = {7: {e: f"f{e}" for e in range(1, 12)}}
lib.downloaded = lambda items: have
check("episode 12 still missing: stays", auto.move_on() == [] and 7 in lib.auto_shows and 8 not in lib.auto_shows)
have[7][12] = "f12"
lib.entries[8]["media"]["status"] = "NOT_YET_RELEASED"
check("next season not out yet: stays", auto.move_on() == [] and 8 not in lib.auto_shows)
lib.entries[8]["media"]["status"] = "FINISHED"
msgs = auto.move_on()
check("all on this PC + next season out: moved on", 8 in lib.auto_shows and 7 not in lib.auto_shows and msgs,
      str(msgs))
check("its first episodes are fetched next", auto.candidates()[:2] == [(8, 1), (8, 2)], str(auto.candidates()))
check("noted under Recent", "moved on" in auto.history[0]["text"])
lib.next_season, lib.downloaded = real_next, real_dl
lib.set_auto(8, False)

print("\n--- free disk space")
lib.set_auto(7, True)
lib.entries[7]["progress"] = 3
w.m.settings["min_free_gb"] = 10 ** 6
n = len(Server.offered)
auto.tick()
check("too little free space: nothing fetched", len(Server.offered) == n and not auto.jobs)
check("... with a warning", "Auto-download skipped" in w.msgs[-1] and auto.care.low, w.msgs[-1])
w.m.settings["min_free_gb"] = 1
auto.tick()
check("enough space: fetching again", len(Server.offered) > n and not auto.care.low)

print("\n--- stopping by hand")
w.m.settings.update(schedule_enabled=False, auto_paused=False)
auto.tick()
jid = next(iter(auto.jobs), None)
jl = auto.jobs.get(jid) or {}
auto.stop_job(jid)
check("Stop this one: off the list, the extension is told to close its page",
      jid not in auto.jobs and Server.cancelled[-1] == jid, str(Server.cancelled))
check("... and that episode isn't fetched again by itself", (7, jl.get("ep")) not in auto.candidates()
      and f"7:{jl.get('ep')}" in auto.skipped(), str(auto.candidates()))
check("... late captures of the stopped page open no download window", auto.owns({"pageUrl": jl.get("url")}))
auto.try_now(jl["url"], "again")
check("asking for it again by hand takes it off the skip list", f"7:{jl.get('ep')}" not in auto.skipped())
auto.waiting[:] = [("https://aniplus.co/episode/9101", "x", False, 0)]
auto.stop_all()
check("Stop everything: line empty, nothing in the browser, paused",
      not auto.waiting and not auto.jobs and auto.paused())
item = {"id": "dl1", "pageUrl": "https://aniplus.co/episode/9008", "job_state": "paused",
        "job": {"output": str(DIR / "Rock S01E08.mkv")}}
lib.episode_ids["9008"] = [7, 8]
removed = []
w.m.items = [item]
w.m.remove = lambda items, delete_pieces=False: removed.append((items, delete_pieces)) or w.m.items.clear()
check("downloads list for the Auto page", auto.downloads() == [item])
auto.cancel_download(item)
check("Cancel download: removed with its pieces deleted, episode skipped",
      removed and removed[0][1] is True and "7:8" in auto.skipped() and not auto.downloads(), str(removed))
auto.set_paused(False)

print("\n--- an episode whose page is looked up while its download already runs")
for jj in list(auto.jobs.values()):
    auto._finish(jj)
w.m.items = [{"id": "dl6", "pageUrl": "https://aniplus.co/episode/9006", "job_state": "downloading",
              "time": time.time() * 1000}]
n_offered = len(Server.offered)
auto._resolve(7, 6)
check("not offered to the browser a second time (2026-12-02: Re:Zero S4E02, then a crash)",
      len(Server.offered) == n_offered and not any(j["ep"] == 6 for j in auto.jobs.values()),
      str(Server.offered[n_offered:]))

print("\n--- an auto episode already downloading, page looked up instantly: no loop (froze the app 2026-12-02)")
for jj in list(auto.jobs.values()):
    auto._finish(jj)
auto.waiting.clear()
lib.set_auto(7, True)
auto.failures.clear()
auto.unskip(7, 5)   # (cancelled in an earlier part of this test)
w.m.items = [{"id": "dl4", "pageUrl": "https://aniplus.co/episode/9004", "job_state": "downloading",
              "time": time.time() * 1000}]
real_episode_url, lib.episode_url = lib.episode_url, lambda mid, ep: None   # (the page isn't known before the lookup)
looked = []
real_watch = lib.watch_link
lib.watch_link = lambda mid, ep, done, _retry=True: looked.append(ep) or real_watch(mid, ep, done)
auto.tick()
t0 = time.time()
while time.time() - t0 < 3:
    app.processEvents()
    time.sleep(0.02)
check("episode 4 (downloading) looked up once, then left alone - no storm of ticks",
      looked.count(4) <= 2 and len(looked) < 10, f"{len(looked)} look-ups: {looked[:20]}")
check("... episode 5 still offered", any(j["ep"] == 5 for j in auto.jobs.values()),
      f"jobs {list(auto.jobs.values())} cands {auto.candidates()} wants {auto._wants_auto()} "
      f"paused {auto.paused()} pace {auto.pace()} fails {auto.failures} skipped {auto.skipped()}")
lib.watch_link, lib.episode_url = real_watch, real_episode_url
lib.set_auto(7, False)
w.m.items = []

print("\n--- the line survives a restart; a failing episode is tried again LATER (not dropped)")
for jj in list(auto.jobs.values()):
    auto._finish(jj)
w.m.items = []
auto.waiting[:] = [("https://aniplus.co/episode/9010", "Rock episode 10", False, 0)]
auto.retry.clear()
auto._save_line()
again = auto_download.AutoDownloader(w)
check("the hand line is kept after an app restart", again.waiting == auto.waiting, str(again.waiting))
auto.waiting.clear()
job = {"id": "r9", "mid": 7, "ep": 9, "url": "https://aniplus.co/episode/9009", "label": "Rock episode 9",
       "start": time.time(), "visible": True, "manual": 2}
auto.jobs["r9"] = job
auto._fail(job, "aniplus's own page for it is broken (Application error)")
r = auto.retry.get(job["url"]) or {}
check("its last try in the line failed: kept for later, not dropped", r.get("n") == 1 and
      3500 < r.get("next", 0) - time.time() < 3700 and not any(x[0] == job["url"] for x in auto.waiting), str(r))
r["next"] = time.time() - 1
auto._retry_due()
check("... an hour later: back in the line", any(x[0] == job["url"] for x in auto.waiting) and r.get("queued"))
auto.waiting[:] = [x for x in auto.waiting if x[0] != job["url"]]
auto._retry_due()
check("taken off the line by you: no more retries", job["url"] not in auto.retry)
auto.retry["https://aniplus.co/episode/9002"] = {"label": "Rock episode 2", "mid": 7, "ep": 2, "n": 3, "next": 0}
auto._retry_due()
check("watched meanwhile (progress 3): never fetched again by itself",
      "https://aniplus.co/episode/9002" not in auto.retry and not any("9002" in x[0] for x in auto.waiting))

print("\n--- a complete season leaves auto-download; switching it on again asks first")
from PySide6.QtWidgets import QMessageBox  # noqa: E402
lib.set_auto(7, True)
real_dl = lib.downloaded
lib.downloaded = lambda items=None: {7: {e: f"C:/v/Rock {e}.mkv" for e in range(4, 13)}}
check("every episode on this PC or watched: complete (watched ones not here: 1-3)", auto.season_complete(7) == [1, 2, 3],
      str(auto.season_complete(7)))
lib.next_season = lambda mid: None
w.msgs.clear()
msgs = auto.move_on()
check("... off auto-download, and you're told why", 7 not in lib.auto_shows and msgs and
      "all 12 episodes are on this PC or watched" in msgs[0], str(msgs))
asked = []
QMessageBox.question = lambda *a, **k: asked.append(a[2]) or QMessageBox.No
check("switched on again: not on, you're asked about the watched ones", auto.turn_on(None, 7) is False
      and 7 not in lib.auto_shows and asked and "1, 2, 3" in asked[0], str(asked))
QMessageBox.question = lambda *a, **k: QMessageBox.Yes
auto.waiting.clear()
auto.turn_on(None, 7)
asked_for = sorted([x[0] for x in auto.waiting] + [j["url"] for j in auto.jobs.values()])
check("... approved: exactly those episodes fetched (line / browser) - auto-download stays off",
      asked_for == [f"https://aniplus.co/episode/{9000 + e}" for e in (1, 2, 3)] and 7 not in lib.auto_shows,
      str(asked_for))
lib.downloaded = real_dl
finish()
