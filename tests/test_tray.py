"""Tray icon: the app's own symbol is loaded, and the right-click menu's quick status (tray_menu.build) from a
fake window - downloads, auto-download line and shows, 4K jobs, Netflix - plus its actions (tray_menu.run)."""
import os
import time

from helpers import WORK, check, finish

import tray_menu
import upscale


class Obj:
    def __init__(self, **k):
        self.__dict__.update(k)


calls = []
auto = Obj(jobs={"j1": {"start": 1, "label": "Re:Zero S3 ep 5", "url": "u"}},
           waiting=[("page1", "Frieren ep 3", False, 0), ("page2", "", False, 1)],
           retry={"page3": {}}, history=[{"ok": False, "label": "Re:Zero", "text": "no server"}],
           paused=lambda: False, _wants_auto=lambda: True,
           set_paused=lambda on: calls.append(("paused", on)), run_now=lambda: calls.append("run"))
lib = Obj(auto_shows={1, 2}, entries={1: {"progress": 4, "media": {"episodes": 16}}},
          media_for=lambda m: {"title": {"english": {1: "Re:Zero & friends", 2: "Frieren"}[m]}})
m = Obj(overall=lambda: {"running": 2, "percent": 45.0, "speed": 3 * 2**20}, items=[], settings={},
        save_settings=lambda: None)
nf = Obj(busy=False, profiles={"a": {"name": "אבי", "last_sync": time.time() - 60},
                               "b": {"name": "דנה", "last_sync": 0, "error": "x"}})
w = Obj(m=m, auto=auto, lib=lib, netflix=nf, colors={},
        status=lambda t: calls.append(("status", t)), show_window=lambda: calls.append("show"),
        show_page=lambda k: calls.append(("page", k)), netflix_sync_now=lambda by_hand: "asked",
        tray=Obj(notify=lambda *a: calls.append(("notify",) + a)), open_settings=lambda: calls.append("settings"))

js = upscale.Jobs(data_dir=WORK / "tray_jobs")
js.jobs = [upscale.Job(id="a", src=r"C:\v\Show S01E01.mkv", engine="fast", status="running", done=50, total=100,
                       fps=10.0),
           upscale.Job(id="b", src=r"C:\v\Show S01E02.mkv", engine="best", status="queued", done=0, total=0)]
upscale._jobs = js

menu = tray_menu.build(w)
flat = []


def walk(entries, depth=0):
    for e in entries:
        if e[0] != "sep":
            flat.append(("  " * depth) + e[1])
        if e[0] == "sub":
            walk(e[2], depth + 1)


walk(menu)
print("\n".join(flat))
text = "\n".join(flat)
check("first line opens the app (bold)", menu[0] == ("default", "Open Video Capture", "show"))
check("downloads: running, % and speed", "Downloads: 2 running · 45% · 3.0 MB/s" in text)
check("auto-download: state + line count in its heading", "Auto-download: working · 2 in line" in text)
check("... the page being tried, the line, the retry count, the shows with progress",
      "Now: Re:Zero S3 ep 5" in text and "Frieren ep 3" in text and "page2" in text
      and "Trying again later: 1" in text and "Re:Zero & friends · 4/16" in text, text)
check("4K: running % in the heading, each job with its state",
      "4K: 50% · +1 waiting" in text and "Show S01E01  ·  50%, " in text and "Show S01E02  ·  waiting" in text)
check("Netflix: last sync per profile, error marked", "Netflix: synced" in text and "דנה: never (error)" in text)
check("ends with Settings and Exit", menu[-1] == ("item", "Exit", "exit") and menu[-2][2] == "settings")

acts = {}


def collect(entries):
    for e in entries:
        if e[0] in ("item", "default"):
            acts[e[1]] = e[2]
        elif e[0] == "sub":
            collect(e[2])


collect(menu)
for a in ("auto_pause", "auto_run", "auto_page", "4k_toggle", "4k_list", "netflix_sync", "settings"):
    check(f"action offered: {a}", a in acts.values(), str(acts))

tray_menu.run(w, "auto_pause")
tray_menu.run(w, "auto_run")
tray_menu.run(w, "auto_page")
tray_menu.run(w, "netflix_sync")
check("actions reach the app", ("paused", True) in calls and "run" in calls and ("page", "auto") in calls
      and ("notify", "Netflix", "asked") in calls, str(calls))
js.save = lambda: None
js._interrupt = lambda: None
tray_menu.run(w, "4k_toggle")
check("4K Pause from the tray pauses the running job", js.get("a")["status"] == "paused")
check("... then the menu offers Go on", any(e[1] == "Go on" for e in tray_menu.upscale_part(w)[0][2]
                                            if e[0] == "item"))

w.auto = None
menu = tray_menu.build(w)
check("a part that fails is left out, the menu still opens", menu[0][0] == "default" and menu[-1][2] == "exit")
upscale._jobs = None

print("\n--- the real tray icon")
os.environ.pop("VC_NO_TRAY", None)
from PySide6.QtWidgets import QApplication  # noqa: E402
app = QApplication.instance() or QApplication([])
import theme  # noqa: E402
import tray  # noqa: E402
ico = WORK / "tray_icon.ico"
check("the app symbol written as .ico, every size in it", theme.save_app_ico(ico)
      and int.from_bytes(ico.read_bytes()[4:6], "little") == len(theme.ICON_SIZES))
t = tray.TrayIcon("Video Capture test", str(ico))
check("tray icon shown", t.available)
check("... with the app's own symbol (not Windows' plain one)", bool(t._load_icon(32)) and bool(t._big_icon))
t._size = 1
t._rescale()
check("the taskbar's scale changed: the icon follows", t._size == tray.icon_size() and bool(t._icon))
t.set_menu(tray_menu.build(Obj()))
check("menu data kept (a broken window gives the plain Open / Settings / Exit)", len(t.menu_data) >= 3)
t.close()
finish()
