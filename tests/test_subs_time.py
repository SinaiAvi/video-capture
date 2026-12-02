"""Hebrew-aware calendar: when an episode first shows up on aniplus is noted (only new ones), each show's delay
after the Japanese airing is learned, and the calendar says "on aniplus" / "Hebrew subs ~<day> <time>"."""
import shutil
import time
from datetime import datetime

from helpers import WORK, check, finish

import home_page
from library import Library, show_key

DATA = WORK / "subs_time"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


class L:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


lib = Library(DATA, listener=L())
lib._resolve = lambda rec: 10      # the aniplus show is AniList 10
lib.map[show_key("ד״ר סטון", 4)] = 10
H = 3600
now = time.time()


def page(eps):
    return {"anime_id": 500, "season": 4, "name": "Dr. Stone", "episodes": {n: f"https://aniplus.co/episode/{n}0"
                                                                            for n in eps}}


lib._store_show(page([1, 2]))
check("first read: nothing 'seen' (it can't tell when they came)", not lib.shows["10"]["seen"])
lib.air_times = {"10": {"3": int(now - 30 * H), "4": int(now - 2 * H), "5": int(now + 5 * 86400)}}
lib._store_show(page([1, 2, 3]))
lib.shows["10"]["seen"]["3"] = now - 4 * H       # (seen 26 h after it aired in Japan)
lib.aniplus["500"]["seen"]["3"] = now - 4 * H
check("a new episode on aniplus: when noted", "3" in lib.shows["10"]["seen"])
d = lib.subs_delay(10)
check("the show's own delay: 26 h", d and abs(d[0] - 26 * H) < 60 and d[1], str(d))
check("Hebrew name from the links (no file yet)", lib.hebrew_name(10).replace(" ", "") == "דרסטון",
      lib.hebrew_name(10))
lib.file_ids[r"c:\users\x\videos\ד״ר סטון עתיד המדע\season 04\ד״ר סטון עתיד המדע s04e16.mkv"] = [10, 16]
check("... from its folder on this PC", lib.hebrew_name(10) == "ד״ר סטון עתיד המדע", lib.hebrew_name(10))

t, color, _ = home_page.subs_text(lib, 10, 3, int(now - 30 * H))
check("out on aniplus: ✓", t == "✓ on aniplus" and color == "success", t)
t, color, _ = home_page.subs_text(lib, 10, 4, int(now - 2 * H))
exp = datetime.fromtimestamp(now - 2 * H + 26 * H)
check("aired, not on aniplus: expected at airing + 26 h", t.startswith("Hebrew subs ~") and exp.strftime("%H:%M") in t, t)
t, _, _ = home_page.subs_text(lib, 10, 5, int(now + 5 * 86400))
check("next week's episode: its expected day", t.startswith("Hebrew subs ~"), t)
t, color, _ = home_page.subs_text(lib, 99, 1, int(now - 40 * H))
check("a show with nothing known, others too few: just 'not on aniplus yet'", t == "not on aniplus yet", t)
lib.note_airing([{"mediaId": 10, "episode": e, "airingAt": int(now + e)} for e in range(1, 40)])
check("air times kept short (26 per show)", len(lib.air_times["10"]) == 26)
finish()
