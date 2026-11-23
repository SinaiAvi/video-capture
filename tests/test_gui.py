"""The PySide6 window, run off-screen (nothing appears on your screen).
Capture -> popup -> Download -> row on the Downloads page with a progress bar -> Finished page."""
import os
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from helpers import Site, capture, check, ensure_media, finish, fresh_dir  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

ensure_media()
site = Site(8804, rate=3 * 1048576)
app = QApplication([])
import gui  # noqa: E402
from gui import PROGRESS_ROLE  # noqa: E402

d = fresh_dir("gui")
(d / "settings.json").write_text('{"notify": false, "folder": "%s"}' % str(d / "out").replace("\\", "\\\\"))
w = gui.MainWindow(port=9704, data_file=d / "captures.json", settings_file=d / "settings.json",
                   keys_file=d / "keys.json")
w.show()
LOG = next((d.parent / "logs").glob("*.log"), None)
log_start = LOG.stat().st_size if LOG else 0


def pump(until, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if until():
            return True
        time.sleep(0.05)
    return False


print("several popups in a row (closed popups are deleted by Qt)")
for n in (5, 6, 7):
    capture(9704, site.base + f"/enc/master.m3u8?n={n}", f"Popup Test עונה 1 פרק {n} – Site", f"https://gui.example/p{n}")
    opened = pump(lambda: any(x.item["pageUrl"].endswith(f"p{n}") for x in w.open_dialogs()), 20)
    check(f"popup {n} opens", opened)
    for x in w.open_dialogs():
        x.reject() if n != 6 else x.close()  # "Later" and the window's X both delete the popup
    pump(lambda: False, 0.5)
p6 = next(x for x in w.m.items if x.get("pageUrl", "").endswith("p6"))
w.show_page("captured")
w.trees["captured"].clearSelection()
for i in range(w.trees["captured"].topLevelItemCount()):
    row = w.trees["captured"].topLevelItem(i)
    if row.data(0, gui.ID_ROLE) == p6["id"]:
        row.setSelected(True)
w.do_action("download")  # the Download button after popups were closed
check("Download button opens a popup after earlier ones were closed",
      pump(lambda: any(x.item is p6 for x in w.open_dialogs()), 5))
for x in w.open_dialogs():
    x.reject()
pump(lambda: False, 0.5)

print("full download through the window")
capture(9704, site.base + "/sep/master.m3u8", "GUI Show עונה 1 פרק 2 – Site", "https://gui.example/ep2")
check("download popup opens", pump(lambda: any(x.item["pageUrl"].endswith("ep2") for x in w.open_dialogs()), 20))
dlg = next(x for x in w.open_dialogs() if x.item["pageUrl"].endswith("ep2"))
check("popup: highest quality, file name, audio", dlg.quality.currentText().startswith("720p")
      and dlg.name.text() == "GUI Show S01E02.mkv" and dlg.audio.currentText().startswith("English"))
check("popup: sorted into series/season folder", "GUI Show\\Season 01" in dlg.final.text())
dlg._download()
w.show_page("downloads")
saw_bar = []


def bar_seen():
    tree = w.trees["downloads"]
    for i in range(tree.topLevelItemCount()):
        g = tree.topLevelItem(i)
        for j in range(g.childCount()):
            data = g.child(j).data(2, PROGRESS_ROLE)
            if data and 0 < data[0] < 1:
                saw_bar.append(data)
    return bool(saw_bar)


check("progress bar on the Downloads page", pump(bar_seen, 30), str(saw_bar[:1]))
check("finishes and moves to Finished", pump(lambda: w.trees["finished"].topLevelItemCount() == 1, 120))
g = w.trees["finished"].topLevelItem(0)
check("grouped by series and season", g.text(0).startswith("GUI Show · Season 1") and g.childCount() == 1, g.text(0))
check("a popup opens again after a finished download",
      (capture(9704, site.base + "/enc/master.m3u8?after", "After Test פרק 1 – Site", "https://gui.example/after")
       or True) and pump(lambda: any(x.item["pageUrl"].endswith("after") for x in w.open_dialogs()), 20))
check("sidebar counts", w.nav["finished"].badge.text() == "1" and w.nav["captured"].badge.text() == "4")
LOG = LOG or next((d.parent / "logs").glob("*.log"), None)
new_log = LOG.read_bytes()[log_start:].decode("utf-8", "replace") if LOG else ""
errors = new_log.count("window error") + new_log.count("error in the app loop")
check("no window errors logged", errors == 0, f"{errors} errors")
w.close()
site.close()
finish()
