"""Show page + wallpapers (offline: AniList and wallhaven answers are canned)."""
import time

from helpers import WORK, check, finish

from PySide6.QtWidgets import QApplication

app = QApplication([])

import show_page  # noqa: E402
import theme  # noqa: E402
import wallpapers  # noqa: E402
from library import Library  # noqa: E402

print("\n--- pure helpers")
t = show_page.episode_titles([{"title": "Episode 3 - Light Trap", "thumbnail": "t3"}, {"title": "Ep 4: Dr. X"}])
check("episode titles from AniList's streaming list", t == {3: {"title": "Light Trap", "thumb": "t3"},
                                                             4: {"title": "Dr. X", "thumb": None}}, str(t))
check("description cleaned", show_page.clean_description("A<br>B &amp; <i>C</i>") == "A\nB & C")
check("wallpaper search tries the series name too",
      wallpapers.query_forms("Dr. STONE: SCIENCE FUTURE") == ["Dr. STONE: SCIENCE FUTURE", "Dr. STONE"])
url = wallpapers.search_url("x", "phone", "8k")
check("phone + 8K = tall pictures of at least 4320x7680, anime, safe only",
      "ratios=portrait" in url and "atleast=4320x7680" in url and "purity=100" in url and "categories=010" in url)
res = wallpapers.parse_results({"data": [
    {"id": "a", "path": "https://w/a.jpg", "resolution": "3840x2160", "purity": "sfw", "thumbs": {"large": "l"}},
    {"id": "b", "path": "https://w/b.jpg", "resolution": "3840x2160", "purity": "sketchy", "thumbs": {}}]})
check("anything not safe-for-work is dropped", [r["id"] for r in res] == ["a"])

print("\n--- show window")
DIR = WORK / "show"
DIR.mkdir(parents=True, exist_ok=True)
(DIR / "library.json").unlink(missing_ok=True)


class L:
    def __getattr__(self, n):
        return lambda *a, **k: None


lib = Library(DIR, listener=L())
med = {"id": 11, "title": {"english": "Rock"}, "episodes": 3, "format": "TV", "status": "FINISHED"}
lib.entries = {11: {"id": 1, "mediaId": 11, "status": "CURRENT", "progress": 1, "media": med}}
lib.franchise = {"11": {"id": 11, "format": "TV", "status": "FINISHED", "episodes": 3, "title": {"english": "Rock"},
                        "startDate": {"year": 2020}, "relations": [["SEQUEL", 12, "TV"], ["SIDE_STORY", 13, "MOVIE"]],
                        "fetched": time.time()},
                 "12": {"id": 12, "format": "TV", "status": "NOT_YET_RELEASED", "episodes": None,
                        "title": {"english": "Rock 2"}, "startDate": {"year": 2027},
                        "relations": [["PREQUEL", 11, "TV"]], "fetched": time.time()},
                 "13": {"id": 13, "format": "MOVIE", "status": "FINISHED", "episodes": 1,
                        "title": {"english": "Rock Movie"}, "startDate": {"year": 2022},
                        "relations": [["PARENT", 11, "TV"]], "fetched": time.time()}}
DETAIL = {"id": 11, "title": {"english": "Rock", "romaji": "Iwa"}, "format": "TV", "episodes": 3, "duration": 24,
          "season": "SPRING", "seasonYear": 2020, "averageScore": 80, "genres": ["Sci-Fi"],
          "description": "About <b>rocks</b>.", "bannerImage": None, "coverImage": {"color": "#336699"},
          "studios": {"nodes": [{"name": "Studio"}]}, "trailer": {"id": "abc", "site": "youtube"},
          "streamingEpisodes": [{"title": "Episode 2 - Stone"}],
          "characters": {"edges": [{"role": "MAIN", "node": {"name": {"full": "Senku"}, "image": {}},
                                    "voiceActors": [{"name": {"full": "VA"}}]}]}}
show_page.anilist.AniList.query = lambda self, q, v=None, auth=True: {"Media": dict(DETAIL, id=v["id"])}
wallpapers.search = lambda q, kind, quality: [{"id": "w1", "url": "u", "thumb": "", "width": 3840, "height": 2160,
                                                "source": "wallhaven"}]


class M:
    items = []
    settings = {}

    def save_settings(self):
        pass


class W:
    m, colors, library_page = M(), theme.DARK, None

    def __init__(self):
        self.lib = lib

    def play_file(self, *a):
        pass

    def status(self, t):
        pass


def pump(cond, secs=5):
    t0 = time.time()
    while time.time() - t0 < secs:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


win = show_page.ShowWindow(W(), 11)
win.show()
check("details arrive (title, facts)", pump(lambda: "Studio" in win.facts.text() and "★ 80%" in win.facts.text()),
      win.facts.text())
rows = [win.seasons.item(i).data(0x0100) for i in range(win.seasons.count())]
check("seasons & movies of the franchise listed in watch order", rows == [11, 13, 12], str(rows))
win.tabs.setCurrentIndex(1)
eps = [win.episodes.topLevelItem(i) for i in range(win.episodes.topLevelItemCount())]
check("episodes listed with watched mark and AniList titles",
      len(eps) == 3 and eps[0].text(2) == "✓" and eps[1].text(2) == "Next" and eps[1].text(1) == "Stone",
      str([(e.text(1), e.text(2)) for e in eps]))
win.tabs.setCurrentIndex(2)
check("about: description and cast", "rocks" in win.about_text.text() and win.cast.count() == 1)
win.tabs.setCurrentIndex(3)
check("wallpapers searched when the tab opens", pump(lambda: win.wall_list.count() >= 1), win.wall_info.text())
lib.set_progress(11, 3)
win.refresh()
check("list changes show up (progress)", "3/3" in win.status_btn.text(), win.status_btn.text())
check("Auto 4K button on the banner", win.a4k_btn.isVisibleTo(win) and win.a4k_btn.text() == "✨ Auto 4K",
      win.a4k_btn.text())
win.set_auto_4k(11, "smooth")
check("Auto 4K on: saved for this show, shown on the button", M.settings.get("auto_4k") == {"11": "smooth"}
      and "4K 1" in win.a4k_btn.text() and "Auto" in win.a4k_btn.text(), (M.settings, win.a4k_btn.text()))
win.set_auto_4k(11, "")
check("Auto 4K off", M.settings.get("auto_4k") == {} and win.a4k_btn.text() == "✨ Auto 4K")
win.open(13)
check("opening a movie from the list, Back returns", win.mid == 13 and win.back_btn.isVisibleTo(win))
win.go_back()
check("back to the show", win.mid == 11)
win.close()
finish()
