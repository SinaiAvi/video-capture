"""Clean space: what can go, the filters, deleting with 4K copies + subtitles, what's in use stays, the window, and the
phone / TV's requests. Only files made here (tests/_work/clean) are deleted."""
import json
import os
import shutil
import threading
import time
import urllib.request

from helpers import WORK, check, finish

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
DIR = WORK / "clean"
shutil.rmtree(DIR, ignore_errors=True)
V = DIR / "Videos"

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

app = QApplication([])
import clean_dialog  # noqa: E402
import clean_space as cs  # noqa: E402
import dup_scan  # noqa: E402
import phone_link  # noqa: E402
import upscale  # noqa: E402
from library import Library, ppath  # noqa: E402
from local_library import parse_release  # noqa: E402

DAY = 86400
now = time.time()


def make(rel, size=1000):
    f = V / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * size)
    return str(f)


eps = [make(f"Smallville/Season 01/Smallville S01E0{n}.mkv") for n in range(1, 6)]
make("Smallville/Season 01/Smallville S01E01.he.srt", 10)
make("Smallville/Season 01/Smallville S01E010.srt", 10)            # another video's: stays
copy1 = make("Smallville/Season 01/4K/Smallville S01E01 [4K Anime4K].mkv", 5000)
film = make("Movies/Thor.2011.1080p.mkv", 3000)
left = make("Movies/4K/Old.Film.2001 [4K Real-ESRGAN].mkv", 9000)  # its film is gone


class L:
    def library_changed(self):
        pass

    def library_message(self, t):
        pass


DIR.joinpath("data").mkdir(parents=True)
lib = Library(DIR / "data", listener=L())
lib.local_files = [{"path": p, "size": os.path.getsize(p), "mtime": now, **parse_release(os.path.basename(p))}
                   for p in eps + [film]]
for i, p in enumerate(eps[:4]):                                    # 1-4 watched 40, 30, 20, 10 days ago
    lib.local_progress[ppath(p)] = {"watched": True, "pos": 1, "dur": 1, "updated": now - (40 - i * 10) * DAY}
lib.local_progress[ppath(film)] = {"watched": True, "updated": now - 2 * DAY}
lib.local_progress[ppath(str(V / "Movies" / "Old.Film.2001.mkv"))] = {"watched": True, "updated": now - 90 * DAY}

xs = cs.scan(lib, [], {cs._key(eps[3])})
by = {x["path"]: x for x in xs}
check("every video once, the 4K copy with its episode", len(xs) == 7 and by[eps[0]]["copies"] == {"fast": 5000}, str(len(xs)))
check("a 4K copy left without its film is found, and known as watched", left in by and by[left]["orphan"] and by[left]["watched"])
check("watched / not watched / in use", by[eps[0]]["watched"] and not by[eps[4]]["watched"] and by[eps[3]]["busy"])
names = lambda r: sorted(os.path.basename(x["path"])[:17] for x in r)  # noqa: E731
check("only watched", len(cs.pick(xs)) == 6)
check("watched over 25 days ago", len(cs.pick(xs, days=25)) == 3, str(names(cs.pick(xs, days=25))))
kept = cs.pick(xs, keep=2)
check("keep the last 2 of each show (films and leftovers aren't a show)", eps[2] not in names(kept)
      and {x["path"] for x in kept} == {eps[0], eps[1], film, left})
check("enough to free 10 000 bytes: longest ago first", [x["path"] for x in cs.enough(xs, 10000)] == [left, eps[0]])

moved = []
dup_scan.to_recycle_bin = lambda ps: (moved.extend(ps), [os.remove(p) for p in ps])[0]   # (not into the real bin)
print("  Recycle Bin takes files here:", cs.fits_recycle_bin(film))
fits = cs.fits_recycle_bin
cs.fits_recycle_bin = lambda p: False
r = cs.delete([by[eps[1]]])
check("doesn't fit in the Recycle Bin: kept, with the reason", os.path.exists(eps[1]) and "good" in r["failed"][0]["why"])
cs.fits_recycle_bin = lambda p: True
r = cs.delete([by[eps[1]], by[eps[3]]])
check("to the Recycle Bin; what's playing stays", moved == [eps[1]] and r["deleted"] == 1 and os.path.exists(eps[3])
      and len(r["failed"]) == 1, str(r))
r = cs.delete([by[eps[0]]], "copies", True)
check("only the 4K copy", r == {"deleted": 1, "freed": 5000, "failed": []} and os.path.exists(eps[0]) and not os.path.exists(copy1))
make("Smallville/Season 01/4K/Smallville S01E01 [4K Anime4K].mkv", 5000)
r = cs.delete([by[eps[0]]], "all", True)
check("the episode with its 4K copy and its own subtitles", r["freed"] == 6010 and not os.path.exists(copy1)
      and (V / "Smallville/Season 01/Smallville S01E010.srt").exists(), str(r))
cs.forget(lib)
check("gone from the list, still known as watched", len(lib.local_files) == 4 and lib.local_progress[ppath(eps[0])]["watched"])


ro = make("Movies/Read.Only.2010.mkv", 10)
os.chmod(ro, 0o444)
check("a read-only film can be deleted too (downloaded ones often are)", cs._remove(ro, True) == "" and not os.path.exists(ro))
held = make("Movies/Held.2010.mkv", 10)
with open(held, "rb"):
    check("really open elsewhere: says so", cs._remove(held, True) == "open in another program")
os.remove(held)

# ---------------------------------------------------------------- the window
class M:
    settings, items = {"phone_link": False}, []

    def save_settings(self):
        pass


class W:
    players, msgs = [], []

    def __init__(self):
        self.lib, self.m = lib, M()

    def status(self, t):
        self.msgs.append(t)


w = W()
upscale._jobs = None
d = clean_dialog.CleanDialog(w)
check("window: nothing ticked at the start", d.ticked() == [] and not d.go.isEnabled())
d.tick(lambda x, on: True)
check("select all = all watched", {x["path"] for x in d.ticked()} == {eps[2], eps[3], film, left}, str(len(d.ticked())))
next(it for it in d._rows() if it.data(0, 256)["path"] == film).setCheckState(0, clean_dialog.Qt.Unchecked)
check("untick one", film not in {x["path"] for x in d.ticked()})
d.box.setText("smallville")
check("hidden by a filter = not ticked any more", {x["path"] for x in d.ticked()} == {eps[2], eps[3]})
d.box.clear()
check("... and not ticked again when shown", {x["path"] for x in d.ticked()} == {eps[2], eps[3]})
asked = []
clean_dialog.QMessageBox.question = lambda *a: (asked.append(a[2]), QMessageBox.No)[1]
d._delete()
check("No = nothing deleted", os.path.exists(eps[2]) and len(asked) == 1)
d.tick(lambda x, on: x["path"] == eps[2])
d.where.setCurrentIndex(1)
clean_dialog.QMessageBox.question = lambda *a: (asked.append(a[2]), QMessageBox.Yes)[1]
d._delete()
check("Yes = the ticked one, for good (said so)", not os.path.exists(eps[2]) and os.path.exists(eps[3]) and os.path.exists(film)
      and "can't be undone" in asked[-1] and "1 (" in d.info.text(), d.info.text()[:80])

# ---------------------------------------------------------------- phone / TV
PORT = 9677
link = phone_link.PhoneLink(w, port=PORT)
tok = link.token
link.set_enabled(True)


def call(method="GET", body=None, token=tok):
    out = {}

    def go():
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/clean", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                out.update(code=r.status, **json.loads(r.read()))
        except urllib.error.HTTPError as e:
            out.update(code=e.code)
    t = threading.Thread(target=go)
    t.start()
    while t.is_alive():
        app.processEvents()
        time.sleep(0.005)
    return out


check("without the pairing code: refused", call(token="wrongwrongwrong1")["code"] == 401
      and call("POST", {"ids": ["x"]}, "wrongwrongwrong1")["code"] == 401)
r = call()
items = {x["label"]: x for x in r["items"]}
check("the list for the phone: no file paths in it", len(items) == 4 and "path" not in json.dumps(r["items"]) and r["drives"], str(list(items)))
r = call("POST", {"ids": [film, "../../x", "nope"], "forever": True})
check("a path or an unknown id deletes nothing", r["code"] == 200 and r["deleted"] == 0 and os.path.exists(film))
check("an empty request is refused", call("POST", {"ids": []})["code"] == 400)
r = call("POST", {"ids": [items["Thor"]["id"]], "forever": True})
check("deleted from the phone", r["deleted"] == 1 and r["freed"] == 3000 and not os.path.exists(film) and w.msgs, str(r))
check("... gone from the list", "Thor" not in {x["label"] for x in call()["items"]})
link.set_enabled(False)
finish()
