"""Where to watch: this PC (with 4K count), aniplus page (or search), Netflix by the learned id or the same name,
with who watched it there."""
import shutil

from helpers import WORK, check, finish

import where
from library import Library, show_key

DATA = WORK / "where"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


class L:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


lib = Library(DATA, listener=L())
lib.entries = {1: {"media": {"id": 1, "title": {"english": "Dr. STONE"}}}, 2: {"media": {"id": 2, "title": {
    "english": "Frieren"}}}}
lib.shows = {"1": {"anime_id": 77}}
lib.netflix_ids = {"8100|1": 1}


class NF:
    profiles = {"a": {"name": "אבי", "items": [{"show": "Dr. STONE", "showId": 8100}]},
                "b": {"name": "דנה_1", "items": [{"show": "Frieren", "showId": 8200}, {"show": "Dr. STONE",
                                                                                        "showId": 8100}]}}


o = dict((t, u) for t, u in where.options(lib, NF(), 1, {1: r"C:\x\a.mkv", 2: r"C:\x\b.mkv"}))
print(" ", list(o))
check("this PC with the number of episodes", o.get("This PC: 2 episodes") == "play")
check("its aniplus page", o.get("aniplus (Hebrew subtitles)") == "https://aniplus.co/anime/77")
check("Netflix by the learned id, with who watched", o.get("Netflix (watched by אבי, דנה)")
      == "https://www.netflix.com/title/8100", str(o))
o2 = dict((t, u) for t, u in where.options(lib, NF(), 2, {}))
check("never synced: Netflix found by the same name", "https://www.netflix.com/title/8200" in o2.values(), str(o2))
check("no aniplus page known: the aniplus search", any(t.startswith("aniplus: search") for t in o2))
check("nothing on this PC: not offered", not any(t.startswith("This PC") for t in o2))
finish()
