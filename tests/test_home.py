"""Home page rails + this week's calendar (offline: the airing schedule is canned)."""
import time

from helpers import WORK, check, finish

from PySide6.QtWidgets import QApplication, QLabel

app = QApplication([])

import home_page  # noqa: E402
import theme  # noqa: E402
from library import Library  # noqa: E402

DIR = WORK / "home"
DIR.mkdir(parents=True, exist_ok=True)
(DIR / "library.json").unlink(missing_ok=True)


class L:
    def __getattr__(self, n):
        return lambda *a, **k: None


lib = Library(DIR, listener=L())
now = int(time.time())


def med(i, title, eps, status="FINISHED", nxt=None, fmt="TV"):
    return {"id": i, "title": {"english": title}, "episodes": eps, "status": status, "format": fmt,
            "nextAiringEpisode": nxt, "coverImage": {}}


lib.entries = {
    1: {"status": "CURRENT", "progress": 3, "updatedAt": 5, "media": med(1, "Airing Show", 12, "RELEASING",
                                                                       {"episode": 6, "airingAt": now + 2 * 86400})},
    2: {"status": "CURRENT", "progress": 4, "updatedAt": 9, "media": med(2, "Old Show", 12)},
    3: {"status": "CURRENT", "progress": 5, "updatedAt": 1, "media": med(3, "Up To Date", 12, "RELEASING",
                                                                       {"episode": 6, "airingAt": now + 86400})},
    4: {"status": "PLANNING", "progress": 0, "updatedAt": 1, "media": med(4, "A Movie", 1, fmt="MOVIE")},
    5: {"status": "CURRENT", "progress": 0, "updatedAt": 99, "media": med(5, "Old Show Part 2", 12)},
}
lib.franchise = {"2": {"id": 2, "format": "TV", "status": "FINISHED", "episodes": 12, "title": {"english": "Old Show"},
                       "startDate": {"year": 2020}, "relations": [["SEQUEL", 5, "TV"]], "fetched": time.time()},
                 "5": {"id": 5, "format": "TV", "status": "FINISHED", "episodes": 12,
                       "title": {"english": "Old Show Part 2"}, "startDate": {"year": 2021},
                       "relations": [["PREQUEL", 2, "TV"]], "fetched": time.time()}}
calls = []


def fake_airing(ids, start, end):
    calls.append(sorted(ids))
    return [{"episode": 6, "airingAt": now + 2 * 86400, "mediaId": 1}, {"episode": 6, "airingAt": now + 86400,
                                                                         "mediaId": 3}]


home_page.fetch_airing = fake_airing


class M:
    items = []


class W:
    m, colors, library_page = M(), theme.DARK, None

    def __init__(self):
        self.lib = lib

    def play_file(self, *a):
        pass


page = home_page.HomePage(W())
page.resize(1400, 900)
page.show()
t0 = time.time()
while time.time() - t0 < 3 and not page.airing:
    app.processEvents()
    time.sleep(0.02)
texts = [x.text() for x in page.body.findChildren(QLabel)]
joined = " | ".join(texts)
check("Up next: shows with new episodes first, with a badge", "2 new" in joined and "Episode 4 – 5 out" in joined,
      joined[:300])
check("Up next: a finished show you're partway through is there too", "8 new" in joined and "Old Show" in joined)
check("caught-up airing show isn't in Up next (it's in the calendar)", "Next: episode 6" not in joined)
check("calendar asked for shows on the list (not completed ones)", calls and calls[0] == [1, 2, 3, 4, 5], str(calls))
check("calendar shows the episodes on their days", "Tomorrow" in joined and joined.count("Ep 6") == 2, joined[-400:])
check("planned movie says Movie", "Movie" in joined)
check("Part 2 waits in Up next until Part 1 is finished", "Old Show Part 2" not in joined)

print("\n--- a show's next episode stopped halfway on this PC: one card, not two")
half = str(WORK / "home_half.mkv")
open(half, "wb").write(b"x")
lib.continue_watching = lambda: [half]
lib.file_target = lambda path, *a: (2, 5) if path == half else None
lib.progress_of = lambda path: {"pos": 534, "dur": 1430} if path == half else {}
cards = page._new_episodes() + page._continue()
lines = [c.findChildren(QLabel) for c in cards]
texts2 = [" ".join(x.text() for x in ls) for ls in lines]
old = [t for t in texts2 if "Old Show" in t]
check("Old Show appears once, as Resume with the time left", len(old) == 1 and "Resume" in old[0]
      and "Episode 5 · 14 min left" in old[0], str(texts2))
check("no separate 'On this PC' card for that file", not any("home_half" in t for t in texts2), str(texts2))
played = []
page.w.play_file = lambda *a: played.append(a)
next(c for c, t in zip(cards, texts2) if "Old Show" in t).on_click()
check("clicking it plays the file from the show's card", played == [(half, 2, 5)], str(played))
finish()
