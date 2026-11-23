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

print("\n--- real AniList (needs internet; skipped when offline)")
try:
    live = anilist.AniList().search("Frieren", 3)
    check("real AniList accepts our requests (no firewall block)", any(m["id"] for m in live))
except anilist.AniListError as e:
    if "No connection" in str(e):
        print("  SKIP  offline")
    else:
        check("real AniList accepts our requests (no firewall block)", False, str(e))

print("\n--- real aniplus pages (needs internet; skipped when offline)")
import aniplus as real_site  # noqa: E402
try:
    real = real_site.parse_show(real_site.fetch("https://aniplus.co/anime/1528"), 1528)
    check("real aniplus show page readable (Frieren S2 = AniList 182255, episodes, seasons)",
          real["anilist_id"] == 182255 and len(real["episodes"]) >= 10 and real["seasons"].get(1) == 395,
          f"{len(real['episodes'])} episodes")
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
w.show_page("finished")
w.show_page("captured")
check("other pages still work", w.page == "captured")
w.close()
finish()
