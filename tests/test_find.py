"""Find: a Hebrew name finds the title under its real English name, where it can be watched (this PC, Netflix in
Israel, free sites), the watchlist, and the page itself. No internet: made-up Trakt / Wikidata / TMDB answers."""
import os
import shutil
import time

from helpers import WORK, check, finish

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import find

DATA = WORK / "find"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)

HARD = {"title": "Die Hard", "year": 1988, "ids": {"trakt": 1, "imdb": "tt0095016", "tmdb": 562}, "country": "us",
        "genres": ["action"], "rating": 8.2, "overview": "x " * 200, "images": {"poster": ["media.trakt.tv/p.webp"]}}
SHTISEL = {"title": "Shtisel", "year": 2013, "ids": {"trakt": 2, "imdb": "tt2", "tmdb": 9}, "country": "il"}
NIGHT = {"title": "Night of the Living Dead", "year": 1968, "ids": {"trakt": 3, "imdb": "tt0063350", "tmdb": 10}}


class Trakt:
    def _call(self, method, path, auth=True):
        if path.startswith("/search/imdb/tt0095016"):
            return [{"type": "movie", "movie": HARD}]
        if path.startswith("/search/imdb/"):
            return [{"type": "episode", "episode": {}}]
        if "Die+Hard" in path:
            return [{"type": "movie", "movie": HARD}]
        return []


def claim(v):
    return [{"mainsnak": {"datavalue": {"value": v}}}]


asked = []
wikidata_busy = [False]
on_netflix = [True]


def get(url, headers=None):
    asked.append(url)
    if "wikidata" in url:
        if wikidata_busy[0]:
            b = find.Busy("busy")
            b.wait = 60
            raise b
        if "list=search" in url:
            return {"query": {"search": [{"title": "Q1"}, {"title": "Q2"}]}}
        return {"entities": {
            "Q1": {"labels": {"he": {"value": "מת לחיות"}, "mul": {"value": "Die Hard"}},
                   "claims": {"P345": claim("tt0095016"), "P1874": claim("443317"), "P31": claim({"id": "Q11424"})}},
            "Q2": {"labels": {}, "claims": {"P345": claim("tt99"), "P31": claim({"id": find.EPISODE})}}}}
    if "providers/regions" in url:
        assert headers["Authorization"] == "Bearer eyJgood"
        return {"results": [{"iso_3166_1": "IL"}]}
    if "themoviedb" in url:
        il = {"link": "https://tmdb/x", "free": [{"provider_name": "Kan"}]}
        if on_netflix[0]:
            il["flatrate"] = [{"provider_name": "Netflix"}]
        return {"results": {"IL": il, "US": {"flatrate": [{"provider_name": "Netflix"}]}}}
    if "archive.org" in url:
        return {"response": {"docs": [{"identifier": "dub", "title": "Night of the Living Dead dubbed"},
                                      {"identifier": "notld", "title": "Night of the Living Dead (1968)", "year": 1968}]}}
    raise AssertionError(url)


F = find.Finder(DATA, Trakt, get)
r = F.search("מת לחיות")
check("a Hebrew name finds the real English title", [i["title"] for i in r] == ["Die Hard"], str(r)[:200])
check("... with its Hebrew name, Netflix page and poster", (r[0]["he"], r[0]["netflix"], r[0]["poster"]) ==
      ("מת לחיות", "443317", "https://media.trakt.tv/p.webp"))
n = len(asked)
F.search("מת לחיות")
check("the same search again doesn't ask Wikidata again", len(asked) == n)
e = F.search("Die Hard")[0]
check("an English search gets the Hebrew name too", e["he"] == "מת לחיות")

s = F.sources(e)
check("without a TMDB token: the Netflix page, marked as not confirmed",
      s == [("Netflix page", "https://www.netflix.com/title/443317", "maybe")], str(s))
try:
    F.connect_tmdb("0123456789abcdef")
    bad = False
except find.FindError:
    bad = True
check("the short API key is refused with a reason", bad and not F.token)
F.connect_tmdb(" eyJgood\n")
check("the token is kept, not readable in the file", F.token == "eyJgood"
      and b"eyJgood" not in (DATA / "tmdb_account.json").read_bytes()
      and find.Finder(DATA, Trakt, get).token == "eyJgood")
s = F.sources(e)
check("on Netflix in Israel + free there", [(x[0], x[2]) for x in s] == [("Netflix", "yes"), ("Free: Kan", "yes")], str(s))
on_netflix[0] = False
check("only on Netflix elsewhere: not offered", not any("Netflix" in x[0] for x in F.sources(e)))
check("Israeli series: Kan, Mako and 13 searches", [x[0] for x in F.sources(find.trakt_item("show", SHTISEL))][-3:]
      == ["Look on Kan", "Look on Mako", "Look on Channel 13"])
check("old public-domain film: the Internet Archive, the right one",
      F.archive(find.trakt_item("movie", NIGHT)) == "https://archive.org/details/notld")
check("newer films are never looked up there", F.archive(e) == "")

F.toggle_want(e)
check("watchlist kept", find.Finder(DATA, Trakt, get).wanted(e) and F.due())
F.apply_check(F.ask())
check("checked once a day", not F.due() and F.due(time.time() + 21 * 3600))
on_netflix[0] = True
check("it came to Netflix: told", [(i["title"], w) for i, w in F.apply_check(F.ask())] == [("Die Hard", "Netflix")])
check("... only once", F.apply_check(F.ask()) == [])

wikidata_busy[0] = True
G = find.Finder(DATA, Trakt, get)
check("Wikidata busy: said, no crash", G.search("משהו") == [] and "Hebrew" in G.notes[0])
n = len(asked)
G.search("אחר")
check("... and left alone for a while", len(asked) == n)


class Lib:
    data_dir = DATA
    trakt_client_id = "x"
    local_progress = {"b1": {"watched": True}}
    local_files = [{"path": "m", "title": "Die Hard", "year": 1988, "series": None},
                   {"path": "m2", "title": "Die Hard", "year": 2013, "series": None},
                   {"path": "b2", "series": "שטיסל", "season": 1, "episode": 2},
                   {"path": "b1", "series": "שטיסל", "season": 1, "episode": 1}]
    trakt_factory = staticmethod(lambda cid: Trakt())

    def trakt_for_file(self, f):
        return None


lib = Lib()
check("the movie on this PC (right year)", [f["path"] for f in find.on_pc(lib, e)] == ["m"])
sh = {**find.trakt_item("show", SHTISEL), "he": "שטיסל"}
fs = find.on_pc(lib, sh)
check("a series by its Hebrew name, next unwatched episode", len(fs) == 2 and find.next_file(lib, fs)["path"] == "b2")

# ---------------------------------------------------------------- the page
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

app = QApplication.instance() or QApplication([])
import theme  # noqa: E402
import find_page  # noqa: E402

played, opened, told = [], [], []
find_page.webbrowser = type("W", (), {"open": staticmethod(opened.append)})
wikidata_busy[0] = False


class Win:
    colors = theme.DARK
    play_file = staticmethod(played.append)
    notify = staticmethod(lambda *a: told.append(a))


Win.lib = lib
p = find_page.FindPage(Win)
p.finder.get = get
p.images.get = lambda *a: None
p.resize(900, 600)
p.box.setText("מת לחיות")
p.search()
t0 = time.time()
while time.time() - t0 < 8 and not (p.rows and p.rows[0].wait.isHidden()):
    app.processEvents()
    time.sleep(0.01)
bt = {b.text(): b for b in (p.rows[0].findChildren(QPushButton) if p.rows else [])}
check("the page: this PC, Netflix, free, watchlist", list(bt) and {"▶  On this PC", "Netflix", "Free: Kan", "✓ Watchlist"}
      <= set(bt), str(list(bt)))
bt["▶  On this PC"].click()
bt["Netflix"].click()
check("play here / open Netflix", played == ["m"] and opened == ["https://www.netflix.com/title/443317"], str(opened))
bt["✓ Watchlist"].click()
check("taken off the watchlist", p.finder.want == [] and p.list_btn.text() == "Watchlist")
p.grab().save(str(WORK / "find.png"))
finish()
