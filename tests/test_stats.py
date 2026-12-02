"""Stats page: numbers from the list, AniList activity and this PC's history (offline: AniList is faked)."""
import time
from datetime import date, datetime, timedelta

from helpers import WORK, check, finish

from PySide6.QtWidgets import QApplication, QLabel

app = QApplication([])

import stats  # noqa: E402
import stats_page  # noqa: E402
import theme  # noqa: E402
from library import Library  # noqa: E402

DIR = WORK / "stats"
DIR.mkdir(parents=True, exist_ok=True)
(DIR / "library.json").unlink(missing_ok=True)
(DIR / "cache" / "stats.json").unlink(missing_ok=True)

# ---------------------------------------------------------------- pure logic
check("progress range", stats._range("3 - 5") == (3, 5) and stats._range("7") == (7, 7) and stats._range(None) is None)
today = date(2026, 11, 25)
d = {today, today - timedelta(days=1), today - timedelta(days=2), today - timedelta(days=10),
     today - timedelta(days=11), today - timedelta(days=12), today - timedelta(days=13)}
check("streak: current + longest", stats.streaks(d, today) == (3, 4), str(stats.streaks(d, today)))
check("streak alive from yesterday", stats.streaks({today - timedelta(days=1)}, today) == (1, 1))
check("streak broken", stats.streaks({today - timedelta(days=2)}, today)[0] == 0)

now = datetime(2026, 11, 25, 21, 0).timestamp()   # a Wednesday
day = 86400
entries = {
    1: {"status": "COMPLETED", "progress": 12, "media": {"id": 1, "title": {"english": "Frieren"}, "episodes": 12}},
    2: {"status": "CURRENT", "progress": 5, "media": {"id": 2, "title": {"english": "Dandadan"}, "episodes": 12}},
    3: {"status": "PLANNING", "progress": 0, "media": {"id": 3, "title": {"english": "Later"}, "episodes": 24}},
    4: {"status": "COMPLETED", "progress": 1, "media": {"id": 4, "title": {"english": "A Movie"}, "episodes": 1}},
}
details = {1: {"duration": 24, "episodes": 12, "genres": ["Adventure", "Fantasy"], "studios": ["Madhouse"]},
           2: {"duration": 24, "episodes": 12, "genres": ["Action", "Comedy"], "studios": ["Science SARU"]},
           3: {"duration": 24, "episodes": 24, "genres": ["Action"], "studios": ["MAPPA"]},
           4: {"duration": 120, "episodes": 1, "genres": ["Fantasy"], "studios": ["Madhouse"]}}
activity = [
    {"t": now - 400 * day, "id": 9, "status": "watched episode", "progress": "1"},            # last year-ish
    {"t": now - 60 * day, "id": 1, "status": "watched episode", "progress": "1 - 10"},
    {"t": now - 59 * day, "id": 1, "status": "watched episode", "progress": "11"},
    {"t": now - 58 * day, "id": 1, "status": "completed", "progress": None},                 # ep 12
    {"t": now - 30 * day, "id": 4, "status": "completed", "progress": None},                 # history entry: 0
    {"t": now - 300 * day, "id": 5, "status": "watched episode", "progress": "1"},
    {"t": now - 5 * day, "id": 5, "status": "completed", "progress": None},                  # history, months later
    {"t": now - 2 * day, "id": 2, "status": "watched episode", "progress": "3 - 4"},           # Monday
    {"t": now - 1 * day, "id": 2, "status": "watched episode", "progress": "5"},
]
local = [{"t": now - 3600, "minutes": 45, "name": "Some Show S01E01"}]
r = stats.compute(entries, details, activity, local, now=now)
check("hours: progress × length + local", abs(r["hours"] - ((12 * 24 + 5 * 24 + 120) / 60 + 0.75)) < 1e-6,
      f"{r['hours']:.2f}")
check("episodes + finished", r["episodes"] == 18 and r["finished"] == 2)
check("this week (Mon-Wed: 2 + 1 + local 1)", r["this_week"] == 4, str(r["this_week"]))
check("this month", r["this_month"] == 4, str(r["this_month"]))
check("streak 3 days (incl. today's local video)", r["streak"] == 3 and r["watched_today"], str(r["streak"]))
check("12 weeks, last = this week", len(r["weeks"]) == 12 and r["weeks"][-1][1] == 4)
check("genres by shows", r["genres"][0][0] in ("Fantasy", "Action") and r["genres"][0][1] == 2)
check("top studio", r["studios"][0] == ("Madhouse", 2))
rv = r["review"]
check("year in review: episodes", rv["episodes"] == 12 + 3 + 1 + 1, str(rv["episodes"]))
check("year in review: finished (not history entries) + top show", rv["finished"] == [1] and rv["top_show"] == (1, 12),
      f"{rv['finished']} {rv['top_show']}")
check("history entry: completed long after episode 1 adds nothing",
      not [e for e in stats.episode_events(activity, details, entries) if e["id"] in (4, 5) and e["finished"] is not None and e["eps"] and e["t"] > now - 40 * day])
check("year in review: busiest month", rv["busiest_month"][0] == (datetime.fromtimestamp(now - 60 * day).month))

# local history: AniList-linked files are not counted twice
lp = {"C:\\a.mkv": {"watched": True, "updated": now, "dur": 1440}, "C:\\b.mkv": {"watched": True, "updated": now, "dur": 600},
      "C:\\c.mkv": {"watched": False, "updated": now, "dur": 600}}
ev = stats.local_events(lp, lambda p: p == "C:\\a.mkv")
check("local: only non-AniList watched files", [e["name"] for e in ev] == ["b"] and ev[0]["minutes"] == 10)

# ---------------------------------------------------------------- page (fake AniList)


class L:
    def __getattr__(self, n):
        return lambda *a, **k: None


calls = []


class FakeApi:
    def __init__(self, token=None):
        pass

    def query(self, q, v=None, auth=True):
        calls.append("details" if "duration" in q else "activity")
        if "duration" in q:
            return {"Page": {"pageInfo": {"hasNextPage": False},
                             "media": [{"id": i, "duration": x["duration"], "episodes": x["episodes"], "format": "TV",
                                        "genres": x["genres"], "studios": {"nodes": [{"name": s} for s in x["studios"]]}}
                                       for i, x in details.items() if i in v["ids"]]}}
        t = time.time()
        acts = [{"id": k, "createdAt": int(t - k * day), "status": "watched episode", "progress": str(k % 3 + 1),
                 "media": {"id": 2}} for k in range(0, 40, 2)]
        return {"Page": {"pageInfo": {"hasNextPage": False}, "activities": acts}}


lib = Library(DIR, listener=L(), api_factory=FakeApi)
lib.entries = entries
lib.user = {"id": 77, "name": "tester"}
for k, (kind, title, src, who) in enumerate([("show", "Smallville", "Video Capture player", None),
                                             ("show", "Wednesday", "Netflix", ["דנה"]),
                                             ("movie", "Glass Onion", "Netflix", ["אבי", "דנה"]),
                                             ("anime", "Frieren", "phone / TV", None),
                                             ("show", "Smallville", "VLC", None)]):
    lib.watch_log.add(kind, title, 1, k + 1, src, who=who, when=time.time() - k * 86400)


class W:
    colors, library_page = theme.DARK, None

    def __init__(self):
        self.lib = lib


app.setStyleSheet(theme.stylesheet(theme.DARK))
page = stats_page.StatsPage(W())
page.resize(1300, 950)
page.show()
t0 = time.time()
while time.time() - t0 < 5 and (page.busy or not page.cache.activity):
    app.processEvents()
    time.sleep(0.02)
for _ in range(10):
    app.processEvents()
check("fetched details + activity once", sorted(calls) == ["activity", "details"], str(calls))
texts = " ".join(x.text() for x in page.body.findChildren(QLabel))
check("tiles shown", "Hours watched" in texts and "Streak" in texts and "Shows finished" in texts)
check("year in review card", f"{datetime.now().year} in review" in texts and "Most watched" in texts)
check("all your watching card (watch log)", f"All your watching in {datetime.now().year}" in texts
      and "Glass Onion" in texts, texts[-400:])
check("cache saved", (DIR / "cache" / "stats.json").exists())
page.refresh()
check("no refetch within the hour", len(calls) == 2, str(calls))
page.grab().save(str(WORK / "stats_page.png"))
page.w.colors = theme.LIGHT
app.setStyleSheet(theme.stylesheet(theme.LIGHT))
page.recolor()
page.refresh()
page.grab().save(str(WORK / "stats_page_light.png"))
finish()
