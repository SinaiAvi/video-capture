"""Library (AniList) logic, the local server's new endpoints, subtitle parsing and the Library page.

Uses a fake AniList - no network, no real account. Runs in tests/_work.
"""
import json
import os
import shutil
import sys
import time
import urllib.request
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from helpers import WORK, check, finish  # noqa: E402

import anilist  # noqa: E402
import library  # noqa: E402
from library import Library, show_key  # noqa: E402

DATA = WORK / "library"
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)


def media(mid, title, eps=12, fmt="TV"):
    return {"id": mid, "title": {"english": title, "romaji": title}, "synonyms": [], "episodes": eps,
            "format": fmt, "seasonYear": 2020}


class FakeAniList:
    remote = {}   # mediaId -> entry
    saved = []
    online = True

    def __init__(self, token=None):
        self.token = token

    def _check(self):
        if not FakeAniList.online:
            raise anilist.AniListError("No connection to AniList")
        if self.token == "expired":
            raise anilist.AuthExpired("expired")

    def viewer(self):
        self._check()
        return {"id": 7, "name": "tester", "avatar": None}

    def list_entries(self, user_id):
        self._check()
        return [dict(e) for e in FakeAniList.remote.values()]

    def save_entry(self, mid, status, progress):
        self._check()
        FakeAniList.saved.append((mid, status, progress))
        e = FakeAniList.remote.setdefault(mid, {"id": 100 + mid, "mediaId": mid, "media": CATALOG[mid]})
        e.update(status=status, progress=progress)
        return {"id": e["id"], "mediaId": mid, "status": status, "progress": progress}

    def entry_id(self, user_id, mid):
        self._check()
        return (FakeAniList.remote.get(mid) or {}).get("id")

    def delete_entry(self, eid):
        self._check()
        for mid, e in list(FakeAniList.remote.items()):
            if e["id"] == eid:
                del FakeAniList.remote[mid]
                return True
        return False

    def search(self, text):
        self._check()
        return [m for m in CATALOG.values() if text.lower().split(" season")[0] in m["title"]["english"].lower()]


CATALOG = {
    1: media(1, "Black Clover", 170),
    2: media(2, "Black Clover Season 2", 12),
    3: media(3, "Frieren: Beyond Journey's End", 28),
    4: media(4, "Frieren: Beyond Journey's End Season 2", 10),
    5: media(5, "Black Clover: Sword of the Wizard King", 1, "MOVIE"),
}
FakeAniList.remote = {
    2: {"id": 102, "mediaId": 2, "status": "CURRENT", "progress": 7, "media": CATALOG[2]},
    3: {"id": 103, "mediaId": 3, "status": "COMPLETED", "progress": 28, "media": CATALOG[3]},
    4: {"id": 104, "mediaId": 4, "status": "PLANNING", "progress": 0, "media": CATALOG[4]},
}


class Listener:
    def __init__(self):
        self.changes, self.messages = 0, []

    def library_changed(self):
        self.changes += 1

    def library_message(self, t):
        self.messages.append(t)


def wait(lib, cond, secs=5):
    t0 = time.time()
    while time.time() - t0 < secs:
        lib.poll()
        if cond():
            return True
        time.sleep(0.02)
    return False


print("\n--- sign-in and sync")
ls = Listener()
lib = Library(DATA, listener=ls, api_factory=FakeAniList)
check("starts signed out", not lib.signed_in)
lib.sign_in_with_token("zq-secret-77")
check("signs in and downloads the list", wait(lib, lambda: lib.signed_in and len(lib.entries) == 3),
      f"{len(lib.entries)} entries")
check("token stored encrypted (not readable as text)",
      "zq-secret-77" not in (DATA / "anilist_account.json").read_text(encoding="utf-8"))
lib2 = Library(DATA, api_factory=FakeAniList)
check("sign-in remembered after restart", lib2.signed_in and lib2.user["name"] == "tester")

# Fake aniplus site: Black Clover season 1 (aniplus show 50) and 2 (show 51). Episode ids are out of
# order on purpose, like the real site.
SITE_EPISODES = {  # aniplus episode id -> (show, episode)
    25438: (51, 8), 19001: (51, 9), 25999: (51, 1), 4001: (50, 1),
}
SITE_SHOWS = {50: {"anilist_id": 1, "season": 1}, 51: {"anilist_id": 2, "season": 2}}
SITE_UNREADABLE = {30001}
site_calls = []


def fake_episode_info(url):
    eid = int(url.rsplit("/", 1)[1])
    site_calls.append(url)
    if eid in SITE_UNREADABLE:
        raise OSError("aniplus not reachable")
    show, ep = SITE_EPISODES[eid]
    return {"episode_id": eid, "anime_id": show, "episode": ep, "anilist_id": SITE_SHOWS[show]["anilist_id"],
            "mal_id": None, "name": f"Show {show}"}


def fake_show_info(anime_id):
    site_calls.append(anime_id)
    eps = {ep: f"https://aniplus.co/episode/{eid}" for eid, (sh, ep) in SITE_EPISODES.items() if sh == anime_id}
    return {"anime_id": anime_id, "anilist_id": SITE_SHOWS[anime_id]["anilist_id"],
            "season": SITE_SHOWS[anime_id]["season"], "name": f"Show {anime_id}", "episodes": eps,
            "seasons": {v["season"]: k for k, v in SITE_SHOWS.items()}}


library.aniplus.episode_info = fake_episode_info
library.aniplus.show_info = fake_show_info

print("\n--- watched on aniplus: the page says exactly which show and episode")
url8 = "https://aniplus.co/episode/25438"
check("answer comes later (page is read in the background)", lib.watched(url8, "anything") == "")
check("episode 8 saved to AniList", wait(lib, lambda: FakeAniList.remote[2]["progress"] == 8)
      and FakeAniList.remote[2]["status"] == "CURRENT")
check("user told what was marked", any("episode 8" in m for m in ls.messages), ls.messages[-1:])
check("every season of the series learned", set(lib.shows) == {"1", "2"} and lib.shows["2"]["episodes"]["9"]
      == "https://aniplus.co/episode/19001")
n_calls = len(site_calls)
check("same episode again does nothing (and needs no page read)",
      lib.watched(url8, "x") == "" and len(site_calls) == n_calls)
links = []
lib.watch_link(2, 9, lambda u, m: links.append(u))
check("Watch next: exact link even though ids are out of order", links == ["https://aniplus.co/episode/19001"])
lib.watch_link(1, 1, lambda u, m: links.append(u))
check("Watch next: other season known too", links[-1] == "https://aniplus.co/episode/4001")
lib.watch_link(2, 10, lambda u, m: links.append((u, m)))
wait(lib, lambda: len(links) == 3)
check("episode not out yet -> show page + message", links[-1][0] == "https://aniplus.co/anime/51"
      and "isn't on aniplus yet" in links[-1][1])
_calls, _many = len(site_calls), []
for _ep in range(10, 50):    # 40 not-yet-out episodes asked at once (phone / "download these"): ONE page read
    lib.watch_link(2, _ep, lambda u, m: _many.append(u))
check("40 asks for the same show at once read its page once, and all get an answer",
      wait(lib, lambda: len(_many) == 40) and len(site_calls) - _calls == 1, (len(_many), site_calls[_calls:]))
lib.watch_link(3, 1, lambda u, m: links.append((u, m)))
check("never-seen show -> aniplus search", "animePage?q=" in links[-1][0])

print("\n--- aniplus page not readable -> page title + match once")
msg = lib.watched("https://aniplus.co/episode/30001", "שם לא מוכר עונה 1 פרק 3 – AniPlus")
wait(lib, lambda: show_key("שם לא מוכר", 1) in lib.unmatched)
check("unknown show waits for matching", show_key("שם לא מוכר", 1) in lib.unmatched, msg)
SITE_UNREADABLE.add(25440)
lib.watched("https://aniplus.co/episode/25440", "תלתן שחור עונה 2 פרק 10 – AniPlus")
check("title fallback still matches obvious shows (Hebrew name)",
      wait(lib, lambda: FakeAniList.remote[2]["progress"] == 10))
lib.match("שם לא מוכר", 1, CATALOG[1])
check("match applies the waiting episode", wait(lib, lambda: FakeAniList.remote.get(1, {}).get("progress") == 3))
check("match remembered", lib.map[show_key("שם לא מוכר", 1)] == 1 and not lib.unmatched)
check("suggestions for Hebrew name come from the user's list",
      [m["id"] for m in lib.suggestions("פרירן", 2)][:1] == [4])

print("\n--- finishing a season, offline changes")
lib.set_progress(4, 10)
wait(lib, lambda: str(4) not in lib.pending)
check("last episode -> Completed", FakeAniList.remote[4]["status"] == "COMPLETED")
FakeAniList.online = False
lib.set_progress(2, 11)
wait(lib, lambda: lib.state == "error")
check("offline change kept as pending", lib.pending.get("2") == {"status": "CURRENT", "progress": 11})
FakeAniList.online = True
lib.sync()
check("pending change uploaded on next sync", wait(lib, lambda: not lib.pending and lib.state == "idle")
      and FakeAniList.remote[2]["progress"] == 11)
FakeAniList.remote[3]["progress"] = 27  # changed on the phone
lib.sync()
check("changes from other devices come down", wait(lib, lambda: lib.entries[3]["progress"] == 27))

print("\n--- removing a show added by mistake")
lib.set_progress(5, 0, "PLANNING", CATALOG[5])
wait(lib, lambda: "5" not in lib.pending)
lib.remove(5)
check("removed from the list here", 5 not in lib.entries)
check("removed on AniList", wait(lib, lambda: 5 not in FakeAniList.remote and not lib.pending))
lib.set_progress(5, 0, "PLANNING", CATALOG[5])
wait(lib, lambda: "5" not in lib.pending)
FakeAniList.online = False
lib.remove(5)
wait(lib, lambda: lib.state == "error")
check("offline removal kept as pending", lib.pending.get("5", {}).get("delete") is True)
FakeAniList.online = True
lib.sync()
check("removal sent on next sync and not brought back",
      wait(lib, lambda: not lib.pending and lib.state == "idle") and 5 not in FakeAniList.remote
      and 5 not in lib.entries)

print("\n--- downloads belong to matched shows")
f = DATA / "Black Clover S02E10.mkv"
f.write_bytes(b"x")
items = [{"job_state": "done", "job": {"output": str(f)}, "pageTitle": "תלתן שחור עונה 2 פרק 10 – AniPlus",
          "pageUrl": "https://aniplus.co/episode/25440"}]
check("downloaded episode found", lib.downloaded(items) == {2: {10: str(f)}})
g = DATA / "x.mkv"
g.write_bytes(b"x")
check("download recognised by its exact aniplus link (no title needed)",
      lib.downloaded([{"job_state": "done", "job": {"output": str(g)}, "pageTitle": "?", "pageUrl": url8}])
      == {2: {8: str(g)}})

print("\n--- expired sign-in")
lib.token = "expired"
lib.sync()
check("expired token signs out", wait(lib, lambda: not lib.signed_in) and "expired" in lib.error)

print("\n--- aniplus pages without anilistId (e.g. all Slime seasons): linked by name + season")
SLIME = {  # aniplus show -> (season, name, episodes {n: episode id})
    495: (1, "Tensei shitara Slime Datta Ken", {1: 7001, 2: 7002}),
    498: (2, "Tensei shitara Slime Datta Ken 2nd Season", {1: 7101}),
    834: (3, "Tensei shitara Slime Datta Ken 3rd Season", {1: 7201}),
    1723: (4, "Tensei shitara Slime Datta Ken 4th Season", {1: 23157, 2: 23270, 3: 23300}),
}


def slime_show(anime_id):
    season, name, eps = SLIME[anime_id]
    return {"anime_id": anime_id, "anilist_id": None, "mal_id": None, "season": season, "name": name,
            "group": "Tensei shitara Slime Datta Ken",
            "episodes": {n: f"https://aniplus.co/episode/{e}" for n, e in eps.items()},
            "seasons": {s: a for a, (s, _n, _e) in SLIME.items()}}


def slime_episode(url):
    eid = int(url.rsplit("/", 1)[1])
    for a, (_s, name, eps) in SLIME.items():
        for n, e in eps.items():
            if e == eid:
                return {"episode_id": eid, "anime_id": a, "episode": n, "anilist_id": None, "mal_id": None,
                        "name": name}
    raise OSError("not found")


def sm(mid, romaji, english, eps, year):
    return {"id": mid, "title": {"romaji": romaji, "english": english}, "synonyms": [], "episodes": eps,
            "format": "TV", "seasonYear": year}


SDIR = DATA / "slime"
SDIR.mkdir()
slib = Library(SDIR, listener=Listener(), api_factory=FakeAniList)
smedia = {101280: sm(101280, "Tensei Shitara Slime Datta Ken", "That Time I Got Reincarnated as a Slime", 24, 2018),
          108511: sm(108511, "Tensei Shitara Slime Datta Ken 2nd Season", "Slime Season 2", 12, 2021),
          116742: sm(116742, "Tensei Shitara Slime Datta Ken 2nd Season Part 2", "Slime Season 2 Part 2", 12, 2021),
          156822: sm(156822, "Tensei Shitara Slime Datta Ken 3rd Season", "Slime Season 3", 24, 2024),
          182205: sm(182205, "Tensei Shitara Slime Datta Ken 4th Season Part 1 & 2",
                     "That Time I Got Reincarnated as a Slime Season 4", 24, 2026)}
for mid, m in smedia.items():
    slib.entries[mid] = {"id": mid, "mediaId": mid, "status": "CURRENT" if mid == 182205 else "COMPLETED",
                         "progress": 1 if mid == 182205 else m["episodes"], "media": m}
order = sorted(smedia)
order = [101280, 108511, 116742, 156822, 182205]
slib.franchise = {str(mid): {"id": mid, "format": "TV", "status": "FINISHED", "episodes": smedia[mid]["episodes"],
                             "title": smedia[mid]["title"], "startDate": {"year": smedia[mid]["seasonYear"],
                                                                          "month": i + 1},
                             "relations": ([["PREQUEL", order[i - 1], "TV"]] if i else []) +
                                          ([["SEQUEL", order[i + 1], "TV"]] if i + 1 < len(order) else []),
                             "fetched": time.time()} for i, mid in enumerate(order)}
library.aniplus.show_info, library.aniplus.episode_info = slime_show, slime_episode
slib.note_page("https://aniplus.co/episode/23157", "")
check("visited episode page: whole series read, season 4 linked by name",
      wait(slib, lambda: slib.shows.get("182205", {}).get("anime_id") == 1723))
check("every aniplus season linked to the right AniList entry (Part 2 not confused with season 2)",
      {k: v.get("media_id") for k, v in slib.aniplus.items()} ==
      {"1723": 182205, "495": 101280, "498": 108511, "834": 156822})

print("\n--- downloads: exact numbers and exact AniList episode, whatever the file name")
line = slib.season_line(182205)
p2 = next(i for i in line if any(j["season"] == i["season"] and j["order"] < i["order"] for j in line))
p1 = [j for j in line if j["season"] == p2["season"] and j["order"] < p2["order"]]
slib.episode_ids["999001"] = [p2["id"], 2]
ex = slib.exact_numbers("https://aniplus.co/episode/999001")
check("Part 2 episode 2 -> numbered on from Part 1 (like TV databases)",
      ex == {"season": p2["season"], "episode": 2 + sum(j["episodes"] for j in p1)}, f"{ex} {p2['label']}")
import naming  # noqa: E402
naming.EXACT = slib.exact_numbers
nm = naming.default_name('ד"ר סטון עונה 4 חלק 2 פרק 2 – AniPlus', "https://aniplus.co/episode/999001")
check("file name uses the exact numbers and keeps ד״ר",
      nm == f"ד״ר סטון S{ex['season']:02d}E{ex['episode']:02d}.mkv", nm)
naming.EXACT = None
f = SDIR / "renamed by hand.mkv"
f.write_bytes(b"x")
slib.downloaded([{"job_state": "done", "job": {"output": str(f)}, "pageUrl": "https://aniplus.co/episode/999001",
                  "pageTitle": "whatever"}])
check("download remembers its AniList episode", slib.file_episode(str(f)) == (p2["id"], 2))
saved_entry = dict(slib.entries[p2["id"]])
slib.map[show_key("Slime Test", p2["season"])] = p2["id"]   # linked by name to Part 2 (like Dr. Stone)
slib.entries[p2["id"]].update(status="CURRENT", progress=1)
n = sum(j["episodes"] for j in p1) + 2
msg = slib._watched_by_title("file:///x.mkv", f"Slime Test S{p2['season']:02d}E{n:02d}")
check("VLC/file name 'E14' of a split season marks Part 2 episode 2 (not Part 2 finished)",
      slib.entries[p2["id"]]["progress"] == 2 and slib.entries[p2["id"]]["status"] == "CURRENT", msg)
total = sum(j["episodes"] for j in p1) + p2["episodes"]
msg = slib._watched_by_title("file:///x.mkv", f"Slime Test S{p2['season']:02d}E{total + 5:02d}")
check("an episode number past the end never finishes a season", slib.entries[p2["id"]]["progress"] == 2
      and "nothing was marked" in msg, msg)
wait(slib, lambda: not slib.pending)
slib.entries[p2["id"]] = saved_entry   # later tests use this list as it was
slib.map.pop(show_key("Slime Test", p2["season"]))

print("\n--- On this PC: shows linked without asking")
slib.urls[show_key("שם שנלמד מאניפלוס", 7)] = {"3": "https://aniplus.co/episode/999001"}
before = dict(slib.map)
slib.local_files = [
    {"path": str(SDIR / "a" / "x S01E02.mkv"), "series": "Folder Of Downloads", "season": 1, "episode": 2,
     "title": "x"},
    {"path": str(f), "series": "Folder Of Downloads", "season": 1, "episode": 3, "title": "x"},
    {"path": str(SDIR / "b.mkv"), "series": "שם שנלמד מאניפלוס", "season": 7, "episode": 1, "title": "b"},
    {"path": str(SDIR / "c.mkv"), "series": "Tensei Shitara Slime Datta Ken", "season": 3, "episode": 5,
     "title": "c"},
    {"path": str(SDIR / "d.mkv"), "series": "Some Unknown Show", "season": 1, "episode": 1, "title": "d"},
]
got = slib.auto_link_local()
check("a folder with an aniplus download is linked by that download",
      slib.map.get(show_key("Folder Of Downloads", 1)) == p2["id"])
check("a Hebrew name aniplus used is linked (kept in library.json, not the Downloads list)",
      slib.map.get(show_key("שם שנלמד מאניפלוס", 7)) == p2["id"])
check("an English release name is linked to the right season of the franchise",
      slib.map.get(show_key("Tensei Shitara Slime Datta Ken", 3)) == 156822, str(got))
check("unknown names are left for Link show…", show_key("Some Unknown Show", 1) not in slib.map)

print("\n--- files on this PC count as downloaded; unwatched counts back")
slib.map[show_key("Split Show", p2["season"])] = p1[0]["id"]          # linked to the season's first part
n14 = sum(j["episodes"] for j in p1) + 2
vid = SDIR / f"Split Show S{p2['season']:02d}E{n14:02d}.mkv"
vid.write_bytes(b"x")
slib.local_files = [{"path": str(vid), "series": "Split Show", "season": p2["season"], "episode": n14, "title": "v"}]
check("a file in a video folder shows as that part's downloaded episode",
      slib.downloaded([]).get(p2["id"], {}).get(2) == str(vid), str(slib.downloaded([])))
saved_entry = dict(slib.entries[p2["id"]])
slib.entries[p2["id"]].update(status="CURRENT", progress=1)
slib.local_mark(str(vid), True)
check("marked watched by hand -> Part 2 episode 2", slib.entries[p2["id"]]["progress"] == 2)
msg = slib.local_mark(str(vid), False)
check("marked unwatched -> counted back to episode 1", slib.entries[p2["id"]]["progress"] == 1, msg)
wait(slib, lambda: not slib.pending)
slib.entries[p2["id"]] = saved_entry
slib.map = before
slib.local_files = []

check("... also with the other kind of slashes", slib.file_episode(str(f).replace("\\", "/")) == (p2["id"], 2))
links = []
slib.watch_link(182205, 2, lambda u, m: links.append(u))
check("Watch next opens the exact episode, not the aniplus search", links == ["https://aniplus.co/episode/23270"])
slib.watched("https://aniplus.co/episode/23270", "x")
check("watched episode marked even though aniplus has no anilistId",
      wait(slib, lambda: slib.entries[182205]["progress"] == 2))
# read before the list was known -> linked later (after the next sync)
s2 = SDIR / "later"
s2.mkdir()
lib_later = Library(s2, listener=Listener(), api_factory=FakeAniList)
lib_later._store_show(slime_show(1723))
check("not linked while the list is unknown", not lib_later.shows and lib_later.aniplus["1723"].get("media_id") is None)
lib_later.entries = {k: dict(v) for k, v in slib.entries.items()}
lib_later.relink_shows()
check("linked once the list is there", lib_later.shows.get("182205", {}).get("anime_id") == 1723)
check("aniplus links survive a restart", Library(s2, api_factory=FakeAniList).aniplus["1723"]["media_id"] == 182205
      if lib_later.save() is None else False)
check("two equally good guesses: no link (better than a wrong one)",
      slib._best_by_name({"anime_id": 9, "name": "Tensei", "season": 9}, list(smedia), {}) is None)

print("\n--- seasons: moving on, not out yet, a sequel a year later")
now = time.time()
# Slime S2 is split: 108511 = Part 1, 116742 = Part 2
line = [i["label"] for i in slib.season_line(182205)]
check("split season: Season 2 Part 1 and Part 2", line == ["Season 1", "Season 2 · Part 1", "Season 2 · Part 2",
                                                            "Season 3", "Season 4"], line)
check("finished season -> Watch next moves on to the next one", slib.next_step(156822) == (182205, 3))
slib.entries[182205]["media"]["nextAiringEpisode"] = {"episode": 4, "airingAt": now + 2 * 86400}
check("episode not aired yet: said so (no aniplus page)", "airs in 2 days" in slib.not_out(182205, 4, now),
      slib.not_out(182205, 4, now))
check("weekly: the episode after airs a week later", "in 9 days" in slib.not_out(182205, 5, now))
check("aired episodes are out", slib.not_out(182205, 3, now) == "")
# Season 5 announced (not on the list): finishing season 4 says it isn't out; when it is out it is added
slib.franchise["182205"]["relations"].append(["SEQUEL", 300, "TV"])
slib.franchise["300"] = {"id": 300, "format": "TV", "status": "NOT_YET_RELEASED", "episodes": None,
                         "title": {"romaji": "Tensei Shitara Slime Datta Ken 5th Season"},
                         "startDate": {"year": 2027, "month": 4}, "relations": [["PREQUEL", 182205, "TV"]],
                         "next_airing": None, "fetched": now}
slib.entries[182205]["progress"] = 23
msg = slib._mark(182205, 24, "x")
check("last episode of a season: next season not out -> told so", "isn't out yet" in msg and 300 not in slib.entries,
      msg)
check("Watch next on a finished season with an announced sequel: 'not out yet'",
      slib.next_step(182205) == (300, 1) and "isn't out yet" in slib.not_out(300, 1))
slib.franchise["300"]["status"] = "RELEASING"
slib.franchise["300"]["next_airing"] = {"episode": 3, "airingAt": now + 86400}
check("sequel airing: episode 1 is out, episode 3 not yet", slib.not_out(300, 1) == "" and slib.not_out(300, 3))
slib.entries[182205]["progress"] = 23
slib.entries[182205]["status"] = "CURRENT"
msg = slib._mark(182205, 24, "x")
check("finishing a season puts the next one (out now) in Watching by itself",
      slib.entries.get(300, {}).get("status") == "CURRENT" and "Moved on" in msg, msg)
# a year later: aniplus adds season 5; the season list read before doesn't have it
SLIME[1900] = (5, "Tensei shitara Slime Datta Ken 5th Season", {1: 30001, 2: 30002})
links = []
slib.watch_link(300, 1, lambda u, m: links.append(u))
check("new season: the series page is read again and Watch next opens the exact episode (no search)",
      wait(slib, lambda: links) and links == ["https://aniplus.co/episode/30001"], links)
check("the new aniplus season is linked", slib.aniplus.get("1900", {}).get("media_id") == 300)
library.aniplus.show_info, library.aniplus.episode_info = fake_show_info, fake_episode_info

print("\n--- real AniList (needs internet; skipped when offline)")
try:
    live = anilist.AniList().search("Frieren", 3)
    check("real AniList accepts our requests (no firewall block)", any(m["id"] for m in live))
except anilist.AniListError as e:
    if "No connection" in str(e):
        print("  SKIP  offline")
    else:
        check("real AniList accepts our requests (no firewall block)", False, str(e))

import aniplus as _ap  # noqa: E402


def _show_page(entries):
    return 'self.__next_f.push([1,' + __import__("json").dumps('{"anime":{"animeId":148,"anilistId":7},"episodes":[%s]}'
                                                               % ",".join(entries)) + '])'


new = _ap.parse_show(_show_page(['{"episode_id":16950,"episodeNumber":1,"requiredMembership":0}',
                                 '{"episode_id":17001,"episodeNumber":2,"requiredMembership":0}']), 148)
old = _ap.parse_show(_show_page(['{"episode_id":5,"title":"x","anime_id":148,"spoiler":null,"episodeNumber":1}',
                                 '{"episode_id":6,"title":"x","anime_id":999,"spoiler":null,"episodeNumber":2}']), 148)
check("aniplus episode lists: the new page format (no anime_id) and the old one",
      new["episodes"] == {1: "https://aniplus.co/episode/16950", 2: "https://aniplus.co/episode/17001"}
      and old["episodes"] == {1: "https://aniplus.co/episode/5"}, (new["episodes"], old["episodes"]))
_n = dict(lib.shows["2"]["episodes"])
lib._store_show({**fake_show_info(51), "episodes": {}})
check("a page read without episodes never wipes the known links", _n and lib.shows["2"]["episodes"] == _n)

lib.franchise["2"] = {**lib.franchise.get("2", {"id": 2, "relations": []}), "format": "TV"}
_g = lib.groups()
check("the season tree is worked out once, and again after a change",
      lib.groups() is _g and (lib.franchise.update({"999": {"id": 999, "format": "TV", "relations": [], "fetched": 0}})
                              or lib.groups() is not _g))
lib.franchise.pop("999")

import safe_json  # noqa: E402
_f = DATA / "x.json"
_f.write_text('{"a": 1}', encoding="utf-8")
check("data file: read, and a daily copy made", safe_json.read(_f, {}, backup=True) == {"a": 1}
      and (DATA / "x.json.bak").exists())
_f.write_bytes(b"\0" * 20)      # what a power cut leaves
check("a broken data file: yesterday's copy is used, the broken one is kept",
      safe_json.read(_f, {}, backup=True) == {"a": 1} and (DATA / "x.json.broken").exists())
check("no file yet: the default", safe_json.read(DATA / "none.json", {"d": 1}, backup=True) == {"d": 1})

import trakt as _tk  # noqa: E402
_t = _tk.Trakt("id")
_asked = []
_t._call = lambda m, p, *a, **k: _asked.append(p) or ([{"n": i} for i in range(250)] if p.endswith("page=1")
                                                      else [{"n": 250 + i} for i in range(30)])
check("Trakt: watched lists past the first 250 are read too", len(_t.watched_shows()) == 280 and len(_asked) == 2)
_t._call = lambda m, p, *a, **k: [{"n": i} for i in range(250)]
check("…a server that ignores the page number: once", len(_t.watched_movies()) == 250)

print("\n--- real aniplus pages (needs internet; skipped when offline)")
import aniplus as real_site  # noqa: E402
try:
    real = real_site.parse_show(real_site.fetch("https://aniplus.co/anime/1528"), 1528)
    check("real aniplus show page readable (Frieren S2 = AniList 182255, seasons)",
          real["anilist_id"] == 182255 and real["seasons"].get(1) == 395, str(real["name"]))
    # (Frieren S2's episodes were taken off aniplus in 11/2026 - the episode list is checked on Black Clover S2)
    bc = real_site.parse_show(real_site.fetch("https://aniplus.co/anime/1874"), 1874)
    check("real aniplus episode list read (Black Clover S2: 9+ episodes, exact /episode/ links)",
          len(bc["episodes"]) >= 9 and all("/episode/" in u for u in bc["episodes"].values()),
          f"{len(bc['episodes'])} episodes")
    s4 = real_site.parse_show(real_site.fetch("https://aniplus.co/anime/1723"), 1723)
    check("real Slime S4 page: no anilistId, but name, group and season 4 (what the name match uses)",
          s4["season"] == 4 and "Slime" in (s4["group"] or "") and s4["seasons"].get(1) == 495, str(s4["name"]))
except OSError:
    print("  SKIP  offline")

print("\n--- local server endpoints")
from capture_server import CaptureServer  # noqa: E402
srv = CaptureServer(port=9677)
srv.start()


def post(path, body, origin=None):
    h = {"Content-Type": "application/json"}
    if origin:
        h["Origin"] = origin
    try:
        return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:9677{path}",
                                                             data=json.dumps(body).encode(), headers=h)).status
    except urllib.error.HTTPError as e:
        return e.code


check("extension can report watched", post("/watched", {"pageUrl": url8, "pageTitle": "x", "position": 1300,
                                                        "duration": 1430}, "chrome-extension://abc") == 200)
check("web pages cannot", post("/watched", {"pageUrl": url8}, "https://evil.example") == 403)
check("sign-in link handover accepted", post("/anilist-auth", {"url": "animetracker://anilist-auth#access_token=t"}) == 200)
check("other links refused", post("/anilist-auth", {"url": "https://x"}) == 400)
check("aniplus page visit accepted", post("/visited", {"pageUrl": "https://aniplus.co/anime/1528"},
                                          "chrome-extension://abc") == 200)
check("other sites' visits refused", post("/visited", {"pageUrl": "https://bank.example/x"},
                                          "chrome-extension://abc") == 400)
evs = [srv.events.get_nowait() for _ in range(srv.events.qsize())]
check("events queued for the window", [e["type"] for e in evs] == ["watched", "anilist-auth", "visited"])
check("a second app copy can ask this one to show its window", post("/show", {}) == 200)
srv.stop()
check("token read from the sign-in link",
      anilist.token_from_redirect("animetracker://anilist-auth#access_token=abc.def&token_type=Bearer") == "abc.def")

print("\n--- subtitles")
from player import parse_subtitles  # noqa: E402
srt = DATA / "a.srt"
srt.write_text("1\n00:00:01,000 --> 00:00:02,500\n<i>שלום</i> עולם\n\n2\n00:01:00,000 --> 00:01:02,000\nBye\n",
               encoding="utf-8")
check("srt parsed", parse_subtitles(srt) == [(1.0, 2.5, "שלום עולם"), (60.0, 62.0, "Bye")])
ass = DATA / "a.ass"
ass.write_text("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
               "Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,{\\i1}Hello, there\\Nline 2\n", encoding="utf-8")
check("ass parsed (styling dropped)", parse_subtitles(ass) == [(3.0, 4.0, "Hello, there\nline 2")])
old = DATA / "b.srt"
old.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nשלום\n".encode("cp1255"))
check("old Hebrew (cp1255) subtitle files read", parse_subtitles(old)[0][2] == "שלום")

print("\n--- Library page")
from PySide6.QtWidgets import QApplication  # noqa: E402
app = QApplication.instance() or QApplication(sys.argv)
import gui  # noqa: E402
import library_page  # noqa: E402
gdir = WORK / "library_gui"
shutil.rmtree(gdir, ignore_errors=True)
gdir.mkdir()
library.AniList = FakeAniList  # the window builds its own Library
w = gui.MainWindow(port=9678, data_file=gdir / "captures.json", settings_file=gdir / "settings.json",
                   keys_file=gdir / "keys.json")
w.lib.api_factory = FakeAniList
w.show()
w.lib.sign_in_with_token("tok")
wait(w.lib, lambda: len(w.lib.entries) >= 3)
w.show_page("library")
app.processEvents()
page = w.library_page
check("list shown (Watching), named from the list even before relations are loaded",
      page.tree.topLevelItemCount() >= 1 and not page.tree.topLevelItem(0).text(0).startswith("#"),
      page.tree.topLevelItem(0).text(0) if page.tree.topLevelItemCount() else "")
# relation graph: Black Clover 1 -> 2, Frieren 3 -> 4
rel = {1: [["SEQUEL", 2, "TV"]], 2: [["PREQUEL", 1, "TV"]], 3: [["SEQUEL", 4, "TV"]], 4: [["PREQUEL", 3, "TV"]]}
w.lib.franchise = {str(i): {"id": i, "format": CATALOG[i]["format"], "status": "FINISHED", "episodes": CATALOG[i]["episodes"],
                            "title": CATALOG[i]["title"], "startDate": {"year": 2017 + i}, "relations": rel.get(i, []),
                            "fetched": time.time()} for i in (1, 2, 3, 4)}
page.set_filter("ALL")
tops = [page.tree.topLevelItem(i).text(0) for i in range(page.tree.topLevelItemCount())]
check("seasons grouped by franchise", sorted(tops) == ["Black Clover", "Frieren"], tops)
labels = [page.tree.topLevelItem(i).child(j).text(0) for i in range(page.tree.topLevelItemCount())
          for j in range(page.tree.topLevelItem(i).childCount())]
check("season labels in the group", any(x.startswith("Season 2") for x in labels), labels)
page.tree.topLevelItem(0).child(0).setSelected(True)
mid = page.current_id()
before = w.lib.entries[mid]["progress"]
page.do("plus")
check("+1 button", w.lib.entries[mid]["progress"] == before + 1)
shots = WORK / "shots"
shots.mkdir(exist_ok=True)
w.grab().save(str(shots / "library.png"))

print("\n--- Library page: folds, columns, toolbar")
from PySide6.QtCore import Qt  # noqa: E402
check("−1 / +1 show the sign once (text, no icon)",
      all(page.action_buttons[k].toolButtonStyle() == Qt.ToolButtonTextOnly and page.action_buttons[k].icon().isNull()
          for k in ("minus", "plus")))
page.set_filter("ALL")
top = page.tree.topLevelItem(0)
key = top.data(0, library_page.GROUP_ROLE)
top.setExpanded(False)
page.refresh()
again = next(r for r in page._all_rows() if r.data(0, library_page.GROUP_ROLE) == key)
check("folded group stays folded after a refresh", not again.isExpanded())
page.fold_all(True)
check("Expand all opens every group", all(page.tree.topLevelItem(i).isExpanded()
                                          for i in range(page.tree.topLevelItemCount())))
page.fold_all(False)
check("Collapse all folds every group", not any(page.tree.topLevelItem(i).isExpanded()
                                                for i in range(page.tree.topLevelItemCount())))
page.tree.header().resizeSection(4, 333)  # like a user dragging the column edge
page._save_later.timeout.emit()
saved = Library(w.lib.data_dir, api_factory=FakeAniList).ui
check("folds and column widths saved in library.json",
      saved.get("fold", {}).get(key) is False and saved.get("columns", {}).get("anilist", [0, 0, 0, 0])[3] == 333,
      str(saved))
w.lib.ui["fold"].pop(key)
w.lib.ui.pop("columns")
page.refresh()
check("unsized columns fit their header text", all(page.tree.columnWidth(i) >= 80 for i in range(1, 5)))
row = next(r for r in page._all_rows() if r.data(0, library_page.MID_ROLE))
check("every cell has its full text as a tooltip", all(row.toolTip(c) for c in range(5) if row.text(c)))
page.add_to_list(CATALOG[5])
check("Add show: switches to Planned and selects the new show",
      page.filter == "PLANNING" and page.current_id() == 5)
# a movie of Black Clover (not on the list): shown under the show, and offered after Add show
w.lib.franchise["1"]["relations"] = [["SEQUEL", 2, "TV"], ["SIDE_STORY", 6, "MOVIE"]]
w.lib.franchise["6"] = {"id": 6, "format": "MOVIE", "status": "FINISHED", "episodes": 1,
                        "title": {"english": "Black Clover: The Movie"}, "startDate": {"year": 2023},
                        "relations": [["PARENT", 1, "TV"]], "fetched": time.time()}
w.lib.entries.pop(5, None)
page.set_filter("ALL")
check("movie not on the list shown under its show",
      any(r.text(0).startswith("Movie (2023)") and r.text(4) == "Add to list" for r in page._all_rows()))
w.lib.entries.pop(2)
offered = []


def fake_exec(d):
    offered.extend(m["id"] for _, m in d.boxes)
    for cb, _ in d.boxes:
        cb.setChecked(True)
    return 1


library_page.AlsoAddDialog.exec = fake_exec
page.add_to_list(CATALOG[2])
page._maybe_suggest()
check("Add show offers the show's movie too, and adds it", offered == [6] and w.lib.entries.get(6, {}).get("status")
      == "PLANNING", str(offered))
print("\n--- Library page: split seasons, moving on, not out yet")
import webbrowser  # noqa: E402
opened = []
webbrowser.open = lambda url, *a, **k: opened.append(url)
w.lib.entries = {k: dict(v) for k, v in slib.entries.items()}
w.lib.franchise = dict(slib.franchise)
w.lib.aniplus, w.lib.shows, w.lib.episode_ids = slib.aniplus, slib.shows, slib.episode_ids
page.set_filter("ALL")
page.fold_all(True)
rows = {r.text(0): r for r in page._all_rows()}
s2 = rows.get("Season 2")
check("Season 2 row with Part 1 and Part 2 below it (their own titles)",
      s2 is not None and [s2.child(i).text(0).split("  ·  ")[0] for i in range(s2.childCount())] == ["Part 1", "Part 2"]
      and "Season 2 Part 2" in s2.child(1).text(0), [r for r in rows][:12])
check("Season 2 adds up its parts' episodes", s2 is not None and s2.text(1) == "24 / 24", s2.text(1) if s2 else "")
w.lib.entries[300]["progress"] = 2  # season 5: episode 3 airs tomorrow
page.refresh()
page.select_media(300)
page.do("next")
check("Watch next on an episode that isn't out: message, no website",
      not opened and "isn't out yet" in w.footer.text(), w.footer.text())
s4 = next(r for r in page._all_rows() if r.data(0, library_page.MID_ROLE) == 300)
check("Next column says when it airs", s4.text(4).startswith("Ep 3 airs"), s4.text(4))
group = next(r for r in page._all_rows() if r.data(0, library_page.GROUP_ROLE) == f"al|{101280}")
page.tree.clearSelection()
group.setSelected(True)
check("selecting the franchise row acts on the season you're on", page.current_id() == 300)
w.lib.entries[300]["progress"] = 0
w.lib.entries[300]["status"] = "PLANNING"
page.refresh()
page.tree.clearSelection()
next(r for r in page._all_rows() if r.data(0, library_page.MID_ROLE) == 182205).setSelected(True)
page.do("next")
check("Watch next on a finished season opens the next season's first episode",
      opened == ["https://aniplus.co/episode/30001"] and w.lib.entries[300]["status"] == "CURRENT", str(opened))
for theme_name in ("dark", "light"):
    w.m.settings["theme"] = theme_name
    w.apply_theme()
    page.set_filter("ALL")
    page.fold_all(True)
    app.processEvents()
    w.grab().save(str(shots / f"library_{theme_name}.png"))
w.show_page("finished")
w.show_page("captured")
check("other pages still work", w.page == "captured")
w.close()
finish()
