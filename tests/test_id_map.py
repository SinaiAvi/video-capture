"""The app's own ID table: every id / name an AniList entry is known by; a Netflix show by its id (title change);
a new season of a show already known by name goes to the franchise's next entry by itself."""
import json
import shutil

from helpers import WORK, check, finish

import id_map
from library import Library, show_key

DATA = WORK / "id_map"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


class L:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


lib = Library(DATA, listener=L())
lib.entries = {154587: {"status": "COMPLETED", "progress": 28, "media": {
    "id": 154587, "idMal": 52991, "title": {"english": "Frieren: Beyond Journey's End", "romaji": "Sousou no Frieren"},
    "synonyms": ["Frieren"], "episodes": 28, "format": "TV"}}}
lib.map = {show_key("פרירן", 1): 154587}
lib.shows = {"154587": {"anime_id": 395, "name": "Sousou no Frieren"}}
lib.season_line = lambda mid: [{"id": 154587, "season": 1, "order": 0}, {"id": 182255, "season": 2, "order": 1}]

print("--- the table")
n = lib.write_id_map()
rows = json.loads((DATA / "id_map.json").read_text(encoding="utf-8"))
r = rows["154587"]
check("one row per entry, with MAL id and aniplus page", n == 1 and r["mal"] == 52991 and r["aniplus"] == 395, str(r))
check("every name it's known by (AniList titles, Hebrew file name)",
      {"Frieren: Beyond Journey's End", "Sousou no Frieren", "פרירן"} <= set(r["names"]), str(r["names"]))

print("\n--- a new season by name")
mid = lib._auto_match("פרירן", 2)
check("season 2 of a show known by its Hebrew name: the franchise's season 2 entry", mid == 182255, str(mid))
check("... remembered", lib.map.get(show_key("פרירן", 2)) == 182255)
check("a name never seen: nothing guessed", lib._auto_match("משהו אחר", 2) is None)

print("\n--- Netflix by its id")
lib.netflix_mode = lambda: "off"
lib.netflix_import([{"show": "Frieren", "showId": 81000, "s": 1, "e": 3, "t": 1790000000000, "who": ["אבי"]}], [])
check("matched once: kept by Netflix id", lib.netflix_ids.get("81000|1") == 154587, str(lib.netflix_ids))
lib.netflix_done = []
lib.map.clear()
lib.entries.clear()          # no title could match any more
lib.netflix_import([{"show": "פרירן (שם חדש)", "showId": 81000, "s": 1, "e": 4, "t": 1790000100000, "who": ["אבי"]}],
                   [])
check("Netflix renamed the show: still known by its id (not waiting for a link)",
      not lib.unmatched, str(lib.unmatched))
check("the Netflix id is in the table", "81000|1" in id_map.build(lib)[154587]["netflix"])
finish()
