"""Disk care (watched-file clean-up, free space), wake timer / sleep again, Hebrew subtitles after a download
(offline: fake Recycle Bin, fake schtasks, fake subtitle sites)."""
import os
import shutil
import time
from pathlib import Path

from helpers import WORK, check, finish

from PySide6.QtWidgets import QApplication

app = QApplication([])

import auto_subs  # noqa: E402
import disk_care  # noqa: E402
from library import Library, _fkey, ppath  # noqa: E402

DIR = WORK / "disk"
shutil.rmtree(DIR, ignore_errors=True)
VIDEOS = DIR / "Videos"
(VIDEOS / "Rock" / "Season 01").mkdir(parents=True)


class L:
    def __getattr__(self, n):
        return lambda *a, **k: None


lib = Library(DIR, listener=L())
lib.entries = {7: {"status": "CURRENT", "progress": 2, "media": {"id": 7, "title": {"english": "Rock"}, "episodes": 12}}}


def video(ep: int) -> str:
    p = VIDEOS / "Rock" / "Season 01" / f"Rock S01E{ep:02d}.mkv"
    p.write_bytes(b"x" * 100)
    lib.file_ids[_fkey(str(p))] = [7, ep]
    return str(p)


f1, f2, f3 = video(1), video(2), video(3)
(VIDEOS / "Rock" / "Season 01" / "Rock S01E01.he.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nשלום\n",
                                                                     encoding="utf-8")
other = VIDEOS / "mine.mkv"           # a video this app didn't download, marked watched: never touched
other.write_bytes(b"y")
lib.local_progress[ppath(str(other))] = {"watched": True, "updated": time.time() - 90 * 86400}


class M:
    def __init__(self):
        self.settings = {"folder": str(VIDEOS), "schedule_enabled": False}
        self.settings_file = str(DIR / "settings.json")
        self.items = [{"id": "a", "job_state": "done", "job": {"output": f1}, "pageUrl": "https://aniplus.co/episode/1"},
                      {"id": "b", "job_state": "done", "job": {"output": f2}, "pageUrl": "https://aniplus.co/episode/2"}]
        self.active = {}
        self.saved = 0

    def _save(self):
        self.saved += 1


class W:
    def __init__(self):
        self.m, self.lib, self.msgs, self.notes, self.players = M(), lib, [], [], []

    def status(self, t):
        self.msgs.append(t)

    def notify(self, *a):
        self.notes.append(a)


w = W()
care = disk_care.DiskCare(w)
recycled = []


def fake_recycle(p):
    recycled.append(p)
    os.remove(p)
    return True


care.recycle = fake_recycle

print("\n--- which files count as watched")
now = time.time()
check("AniList progress 2: episodes 1-2 watched, 3 not", care.watched_since(f1, now) == now
      and care.watched_since(f2, now) == now and care.watched_since(f3, now) is None)
check("a file this app didn't download is never a candidate", str(other) not in care._files())
check("nothing due today with 7 days", care.due(now) == [])
check("off by default: nothing happens", care.clean(now + 30 * 86400) == [] and os.path.exists(f1))
check("'since' remembered across restarts", disk_care.DiskCare(w).seen.get(os.path.normcase(f1)) == now)

print("\n--- Recycle Bin after N days")
w.m.settings.update(cleanup_mode="recycle", cleanup_days=7)
lib.local_progress[ppath(f2)] = {"watched": False, "pos": 300, "updated": now}   # being watched again
done = care.clean(now + 8 * 86400)
check("watched 8 days ago -> Recycle Bin, with its subtitles", recycled == [f1, str(Path(f1).with_suffix(".he.srt"))]
      and not os.path.exists(f1), str(recycled))
check("being watched again: kept", os.path.exists(f2))
check("not watched: kept", os.path.exists(f3))
check("one notification", len(w.notes) == 1 and "Recycle Bin" in w.notes[0][1], str(w.notes))
check("only on a local disk (else Windows would delete for good)", disk_care.recycle(r"\\nohost\share\x.mkv") is False)
care.recycle = lambda p: False
lib.local_progress.pop(ppath(f2))
care.seen[os.path.normcase(f2)] = now - 30 * 86400
check("Recycle Bin refused: the file stays", care.clean(now) == [] and os.path.exists(f2))
care.recycle = fake_recycle

print("\n--- move to another folder")
dest = DIR / "Archive"
w.m.settings.update(cleanup_mode="move", cleanup_to=str(dest))
lib.local_progress[ppath(f2)] = {"pos": 1400, "dur": 1440, "watched": True, "updated": now - 10 * 86400}
lib.resume[ppath(f2)] = 1400
done = care.clean(now)
moved = dest / "Rock" / "Season 01" / "Rock S01E02.mkv"
check("moved, keeping <show>\\Season NN", moved.exists() and not os.path.exists(f2), str(done))
check("the app's records follow the file", lib.file_ids.get(_fkey(str(moved))) == [7, 2]
      and ppath(str(moved)) in lib.local_progress and w.m.items[1]["job"]["output"] == str(moved))
check("not watched: still not touched", os.path.exists(f3) and str(other) and other.exists())
w.m.settings["cleanup_mode"] = "move"
w.m.settings["cleanup_to"] = ""
check("move without a folder: does nothing", care.clean(now + 99 * 86400) == [])
p = VIDEOS / "Rock" / "Season 01" / "Rock S01E03.mkv"
lib.entries[7]["progress"] = 3
w.players = [type("P", (), {"path": p})()]
w.m.settings.update(cleanup_mode="recycle", cleanup_days=0)
r = care.clean(now + 99 * 86400)
check("open in the player: kept (the other watched one went)", p.exists() and not any("E03" in x for x in r) and len(r) == 1, f"{r} {p.exists()} {care._open_in_player()}")
w.players = []

print("\n--- free space")
w.m.settings["min_free_gb"] = 0
check("0 = no check", care.space_ok())
w.m.settings["min_free_gb"] = 10 ** 7
check("too little: no, with one warning", not care.space_ok() and "Auto-download skipped" in w.msgs[-1])
n = len(w.notes)
care.space_ok()
check("... not repeated every minute", len(w.notes) == n)
w.m.settings["min_free_gb"] = 1
check("enough", care.space_ok() and not care.low)
check("free_gb of a folder that doesn't exist yet = its drive", (disk_care.free_gb(str(DIR / "no" / "such")) or 0) > 0)

print("\n--- wake the PC (Task Scheduler - faked, nothing is created)")
calls = []


class R:
    def __init__(self, code=0, err=""):
        self.returncode, self.stderr, self.stdout = code, err, ""


def fake_run(cmd, **k):
    calls.append(cmd)
    if "/XML" in cmd:
        xml = Path(cmd[cmd.index("/XML") + 1]).read_text(encoding="utf-16")
        calls.append(xml)
    return R()


ok, msg = disk_care.set_wake_task(True, "01:30", fake_run, DIR)
xml = calls[1]
check("schtasks /Create with a WakeToRun daily task at the schedule start", ok and calls[0][:4] == [
    "schtasks", "/Create", "/TN", disk_care.TASK] and "<WakeToRun>true</WakeToRun>" in xml
      and "T01:30:00" in xml and "--wake" in xml and "<DaysInterval>1</DaysInterval>" in xml, msg)
check("the temporary XML file is removed", not (DIR / "video-capture-wake-task.xml").exists())
calls.clear()
ok, msg = disk_care.set_wake_task(False, run=lambda cmd, **k: calls.append(cmd) or R(1, "ERROR: cannot find the file"))
check("removed (also fine when it isn't there)", ok and calls[0][:2] == ["schtasks", "/Delete"])
ok, msg = disk_care.set_wake_task(True, "02:00", lambda cmd, **k: R(1, "Access is denied."))
check("failure is reported", not ok and "Access is denied" in msg)

print("\n--- Settings card saves, creates / removes the task only on change")
from gui_dialogs import SettingsDialog  # noqa: E402

s = {"schedule_enabled": True, "schedule_from": "01:00", "schedule_to": "07:00"}
dlg = SettingsDialog(None, s, lambda: None)
check("defaults: clean-up off, 5 GB, wake off, subtitles on",
      dlg.auto_subs.isChecked() and disk_care.opt(s, "cleanup_mode") == "off" and disk_care.opt(s, "min_free_gb") == 5)
card = dlg._disk_save
calls.clear()
for cb in dlg.findChildren(type(dlg.auto_subs)):
    if cb.text().startswith("Wake the PC"):
        cb.setChecked(True)
msg = card(s, fake_run)
check("ticked + schedule on: task created", s.get("wake_task_at") == "01:00" and calls and calls[0][1] == "/Create", msg)
calls.clear()
card(s, fake_run)
check("saved again unchanged: schtasks isn't run again", not calls)
s["schedule_from"] = "02:00"
card(s, fake_run)
check("schedule start changed: task updated", s["wake_task_at"] == "02:00" and calls and calls[0][1] == "/Create")
calls.clear()
for cb in dlg.findChildren(type(dlg.auto_subs)):
    if cb.text().startswith("Wake the PC"):
        cb.setChecked(False)
card(s, fake_run)
check("unticked: task removed", not s.get("wake_task_at") and calls and calls[0][1] == "/Delete")
dlg.deleteLater()

print("\n--- keep awake while working, sleep again after a wake-up")
slept = []
care.sleep = lambda: slept.append(1)
care.idle = lambda: 10 ** 6
w.m.settings.update(wake_pc=True, schedule_enabled=True, schedule_from="00:00", schedule_to="23:59", cleanup_mode="off")


class Auto:
    work = True

    def busy(self):
        return self.work


w.auto = Auto()
t = time.time()
care.last_tick = t - 3 * 3600           # the minute timer stood still for 3 h: the PC was asleep
care.tick(t)
check("woke up noticed, line working: kept awake", care.woke_at == t and care.awake is True and not slept)
w.auto.work = False
care.tick(t + 60)
care.tick(t + 120)
check("line done, 2 quiet minutes, nobody touched the PC: back to sleep", slept == [1] and care.awake is False)
care.tick(t + 180)
check("only once", slept == [1])
care.last_tick = t - 3 * 3600
care.tick(t)
care.idle = lambda: 5                   # someone is using the PC
care.tick(t + 60)
care.tick(t + 120)
check("someone used the PC since it woke: no sleep", slept == [1])
care.woke_at = 0
care.idle = lambda: 10 ** 6
care.last_tick = t + 100
care.tick(t + 160)
care.tick(t + 220)
check("PC was on all along (no gap): never put to sleep", slept == [1])
w.m.settings["wake_pc"] = False
care.tick(t + 280)
check("option off: no keep-awake", care.awake is False)

print("\n--- Hebrew subtitles after a download")


class Api:
    SUB_EXT = (".srt",)
    calls = []

    def imdb_search(self, name, trakt=""):
        self.calls.append(("imdb", name))
        return [{"imdb": "tt1", "kind": "movie"}, {"imdb": "tt2", "kind": "series", "title": name}]

    def wizdom_search(self, imdb, season, episode):
        self.calls.append(("wizdom", imdb, season, episode))
        return [{"id": "9", "name": "Show.S02E03.WEB", "source": "Wizdom", "lang": "he"}]

    def rank(self, r, name):
        return r

    def wizdom_download(self, sid):
        return "x.srt", ("1\n00:00:01,000 --> 00:00:02,000\n" + "שלום " * 20 + "\n").encode()

    def opensubtitles_search(self, *a):
        self.calls.append(("os",) + a)
        return []

    @staticmethod
    def save_next_to(video, name, data, lang):
        import subtitles
        return subtitles.save_next_to(video, name, data, lang)


api = Api()
v = DIR / "Show" / "Season 02" / "Show S02E03.mkv"
v.parent.mkdir(parents=True)
v.write_bytes(b"v")
got = auto_subs.fetch(v, "", "", {}, None, api)
check("Wizdom by the show's IMDb id + season/episode, saved next to the video",
      got.endswith("Show S02E03.he.srt") and ("wizdom", "tt2", 2, 3) in api.calls and Path(got).exists(), got)
api.calls.clear()
check("a subtitle file is already there: nothing fetched", auto_subs.fetch(v, settings={}, api=api) == "" and not api.calls)
m = DIR / "Movie Night.mkv"
m.write_bytes(b"m")
api.wizdom_search = lambda imdb, s, e: api.calls.append(("wizdom", imdb, s, e)) or []
got = auto_subs.fetch(m, "", "", {"opensubtitles_api_key": "k"}, None, api)
check("a movie: by the movie id; nothing on Wizdom -> OpenSubtitles (with a key)",
      ("wizdom", "tt1", None, None) in api.calls and any(c[0] == "os" and c[2] == "tt1" for c in api.calls), str(api.calls))

subs = auto_subs.AutoSubs(w)
aniplus = {"pageUrl": "https://aniplus.co/episode/5", "job": {"output": str(v), "subs": []}}
embedded = {"pageUrl": "https://x.com/v", "job": {"output": str(v), "subs": [{"lang": "en"}]}}
plain = {"pageUrl": "https://x.com/v", "job": {"output": str(v), "subs": []}}
check("aniplus downloads skipped (Hebrew is burned in)", not subs.wanted(aniplus, "done"))
check("downloads with subtitle tracks skipped", not subs.wanted(embedded, "done"))
check("others: fetched", subs.wanted(plain, "done") and not subs.wanted(plain, "failed"))
w.m.settings["auto_subs"] = False
check("switch in Settings", not subs.wanted(plain, "done"))
import subprocess  # noqa: E402

from downloader import find_tool  # noqa: E402

ff, fp = find_tool("ffmpeg"), find_tool("ffprobe")
if ff and fp:
    srt = DIR / "t.srt"
    srt.write_text("1\n00:00:00,100 --> 00:00:00,900\nhi\n", encoding="utf-8")
    plain_v, sub_v = DIR / "plain.mkv", DIR / "withsub.mkv"
    base = [ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x64:d=1"]
    subprocess.run(base + [str(plain_v)], capture_output=True)
    subprocess.run(base + ["-i", str(srt), "-map", "0", "-map", "1", "-c:s", "srt", str(sub_v)], capture_output=True)
    check("ffprobe sees an embedded subtitle track", auto_subs.has_sub_stream(sub_v, fp))
    check("no subtitle track -> fetch", plain_v.exists() and not auto_subs.has_sub_stream(plain_v, fp))
finish()
