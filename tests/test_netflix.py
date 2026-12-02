"""Netflix history of every profile: kept once, only newer asked for, nightly timing, server routes, Library rows.
No network, no Netflix account: the extension's report is made up here."""
import json
import time
import urllib.request

from helpers import WORK, check, finish, fresh_dir

import netflix

d = fresh_dir("netflix")
nf = netflix.NetflixHistory(d)

DAY = 86400 * 1000
now = int(time.time() * 1000)


def ep(t, n, show="Vinland Saga", sid=81000, season="Season 2"):
    return {"t": t, "id": 9000 + n, "title": f"Episode {n}", "show": show, "showId": sid, "season": season}


report = {"profiles": [
    {"guid": "AAAA", "name": "אבי", "items": [ep(now - k * DAY, 24 - k) for k in range(5)] +
     [{"t": now - 9 * DAY, "id": 777, "title": "Ghosted", "show": "", "showId": None, "season": ""}]},
    {"guid": "BBBB", "name": "דנה", "items": [ep(now - 2 * DAY, 3, "Emily in Paris", 82000, "Season 4")]},
    {"guid": "CCCC", "name": "דנה_1", "items": [], "error": "HTTP 400: PersistedQueryNotFound"},
]}

print("--- merge")
job = nf.new_job()
check("first sync asks for everything", job["since"] == {} and nf.busy)
msg = nf.merge(report)
check("kept per profile", len(nf.profiles["AAAA"]["items"]) == 6 and len(nf.profiles["BBBB"]["items"]) == 1, msg)
check("names kept (Hebrew)", nf.profiles["AAAA"]["name"] == "אבי")
check("a profile that couldn't be read says why", "PersistedQueryNotFound" in nf.profiles["CCCC"]["error"]
      and "PersistedQueryNotFound" in msg, msg)
check("not busy any more", not nf.busy)
nf.merge(report)
check("the same report again adds nothing", len(nf.profiles["AAAA"]["items"]) == 6)
job = nf.new_job()
check("next sync asks only for what is newer", job["since"]["AAAA"] == now and job["since"]["BBBB"] == now - 2 * DAY,
      str(job["since"]))
nf2 = netflix.NetflixHistory(d)
check("kept after a restart", len(nf2.profiles["AAAA"]["items"]) == 6 and nf2.last_run)

print("\n--- for the Library")
rows = nf.titles("AAAA")
check("one row per show / movie, newest first", [r["name"] for r in rows] == ["Vinland Saga", "Ghosted"], str(rows))
check("a show: how many episodes, the latest one", rows[0]["count"] == 5 and rows[0]["latest"] == "Episode 24"
      and rows[0]["kind"] == "show" and rows[0]["netflix_id"] == 81000)
check("a movie", rows[1]["kind"] == "movie" and rows[1]["netflix_id"] == 777)

print("\n--- from 2026 only, one row per person")
old = int(time.mktime((2025, 12, 31, 12, 0, 0, 0, 0, -1)) * 1000)
nf.merge({"profiles": [{"guid": "CCCC", "name": "דנה_1",
                        "items": [ep(old, 1, "Old Show", 1), ep(now - 3 * DAY, 2, "New Show", 2)]}]})
check("an item from before 2026 isn't kept", len(nf.profiles["CCCC"]["items"]) == 1
      and all(i["t"] >= nf.floor for i in nf.profiles["CCCC"]["items"]))
job = nf.new_job()
check("a sync reads only what is new, and never before 2026", job["since"]["CCCC"] == now - 3 * DAY
      and job["floor"] == nf.floor and job["since"]["BBBB"] >= nf.floor)
nf.profiles["DDDD"] = {"name": "x", "items": [{"t": old, "id": 5, "title": "t", "show": "", "showId": None,
                                               "season": ""}]}
nf.save()
nf3 = netflix.NetflixHistory(d)
check("kept data from before 2026 is dropped when the app starts", nf3.profiles["DDDD"]["items"] == [])
del nf.profiles["DDDD"]
nf.save()
check("'דנה' and 'דנה_1' are one person", sorted(nf.groups().get("דנה") or []) == ["BBBB", "CCCC"], str(nf.groups()))
rows = nf.titles(nf.groups()["דנה"])
check("... their titles together, newest first", [r["name"] for r in rows] == ["Emily in Paris", "New Show"],
      str([r["name"] for r in rows]))
check("other names stay apart", netflix.base_name("אבי") == "אבי" and netflix.base_name("Dana 2") == "Dana")
nf.asked = 0

print("\n--- nightly")
lt = time.localtime()
at4 = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 4, 0, 0, 0, 0, -1))
nf.last_run, nf.asked = at4 - 3600, 0
check("before 04:00: not yet", not nf.due(4, at4 - 60))
check("04:00: due", nf.due(4, at4 + 1))
check("the PC was off at 04:00: later that day", nf.due(4, at4 + 5 * 3600))
nf.last_run = at4 + 10
check("done today: not again", not nf.due(4, at4 + 5 * 3600))
nf.last_run, nf.asked = at4 - 3600, time.time()
check("not while a sync is running", not nf.due(4, at4 + 1))

print("\n--- server")
from capture_server import CaptureServer  # noqa: E402
srv = CaptureServer(port=38991)
srv.start()
H = {"Origin": "chrome-extension://test", "Content-Type": "application/json"}


def call(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:38991{path}", data=json.dumps(body).encode() if body is not None else None,
                                 headers=H, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


check("nothing asked: no job", call("/netflix-next") == {"job": None})
srv.ask_netflix({"id": "j1", "since": {"AAAA": 5}})
check("asked: the extension gets it once", call("/netflix-next")["job"]["id"] == "j1" and
      call("/netflix-next")["job"] is None)
big = {"id": "j1", "report": {"profiles": [{"guid": "AAAA", "name": "x", "items": [ep(k, k) for k in range(9000)]}]}}
check("a big first sync (9000 items) is accepted", call("/netflix-history", big) == {"ok": True})
ev = srv.events.get(timeout=2)
check("... and handed to the app", ev["type"] == "netflix-history" and len(ev["report"]["profiles"][0]["items"]) == 9000)
check("Sync now from outside (phone, tests)", call("/netflix-sync-now", {}) == {"ok": True}
      and srv.events.get(timeout=2)["type"] == "netflix-sync-now")
try:
    urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:38991/netflix-next",
                                                  headers={"Origin": "https://evil.example"}), timeout=5)
    check("a web page can't ask", False)
except urllib.error.HTTPError as e:
    check("a web page can't ask", e.code == 403)
srv.stop() if hasattr(srv, "stop") else None
finish()
