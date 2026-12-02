"""Changing the order: 4K jobs (▲ / ▼ in the 4K files window) and the auto-download line (▲ Up / ▼ Down)."""
import time

from helpers import WORK, check, finish, fresh_dir

from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem, QAbstractItemView

app = QApplication([])

import theme  # noqa: E402
import upscale  # noqa: E402

d = fresh_dir("order")
jobs = upscale.Jobs(d, settings={})
calls = {"interrupt": 0, "kick": 0}
jobs._interrupt = lambda: calls.__setitem__("interrupt", calls["interrupt"] + 1)
jobs.kick = lambda: calls.__setitem__("kick", calls["kick"] + 1)


def J(i, st):
    return upscale.Job(id=i, src=f"C:/v/{i}.mkv", out=f"C:/v/4K/{i}.mkv", engine="best", level="high", status=st,
                       done=0, total=100, fps=0.0, error="", added=time.time(), finished=0)


def order():
    return "".join(j["id"] for j in jobs.jobs)


print("--- 4K jobs")
jobs.jobs = [J("a", "done"), J("b", "running"), J("c", "queued"), J("d", "paused"), J("e", "queued")]
jobs.move("e", -1)
check("waiting one up: swaps with the one above it", order() == "abced", order())
check("... the running one goes on (nothing waiting is above it)", jobs.get("b")["status"] == "running"
      and calls["interrupt"] == 0)
jobs.move("c", -1)
check("waiting one moved above the running one: first now", order() == "acbed", order())
check("... it takes over: the running one waits again, its tool stopped",
      jobs.get("b")["status"] == "queued" and calls["interrupt"] == 1, str(calls))
jobs.get("b")["status"] = "running"     # (as the worker would after the switch... here: back to a running b)
jobs.get("c")["status"] = "queued"
jobs.move("b", 1)
check("the running one moved below a waiting one: that one takes over", order() == "acebd" or order() == "acbed",
      order())
jobs.jobs = [J("a", "done"), J("b", "queued"), J("c", "queued")]
jobs.move("b", -1)
check("finished jobs don't count: the first unfinished can't go higher", order() == "abc", order())
jobs.move("c", 1)
check("the last can't go lower", order() == "abc", order())
jobs.move("a", 1)
check("a finished job isn't moved", order() == "abc", order())
jobs.move("c", -1)
saved = [j["id"] for j in upscale.json.loads((d / upscale.JOBS_FILE).read_text("utf-8"))]
check("the new order is saved (kept after closing the app)", saved == ["a", "c", "b"], str(saved))

print("\n--- the 4K files window")
import upscale_dialog  # noqa: E402
upscale._jobs = jobs if hasattr(upscale, "_jobs") else None
upscale.jobs = lambda *a, **k: jobs
jobs.jobs = [J("one", "running"), J("two", "queued"), J("three", "queued"), J("four", "done")]
jobs.get("one").update(done=40, fps=3.4)
w = upscale_dialog.open_jobs_window(None, {}, lambda: None, theme.DARK)
app.processEvents()
w._dirty = True
w._refresh_jobs()
rows = w.job_rows
check("one row per job", set(rows) == {"one", "two", "three", "four"})
check("▲ off for the first, ▼ off for the last unfinished, none on a finished one",
      not rows["one"]["up"].isEnabled() and rows["one"]["down"].isEnabled()
      and rows["three"]["up"].isEnabled() and not rows["three"]["down"].isEnabled()
      and not rows["four"]["up"].isVisible())
rows["three"]["up"].click()
app.processEvents()
w._dirty = True
w._refresh_jobs()
pos = [w.job_box.indexOf(rows[i]["w"]) for i in ("one", "three", "two", "four")]
check("▲ moves it, and the rows follow the new order", order() == "onethreetwofour" and pos == sorted(pos),
      f"{order()} {pos}")
check("opening it again gives the same window", upscale_dialog.open_jobs_window(None, {}, lambda: None) is w)
w.grab().save(str(WORK / "order" / "jobs_window.png"))
w.close()
app.processEvents()

print("\n--- auto-download line")
import auto_page  # noqa: E402


class Auto:
    def __init__(self, n):
        self.waiting = [(f"https://aniplus.co/episode/{k}", f"ep {k}", False, 0) for k in range(n)]

    def move_waiting(self, k, to=0):
        self.waiting.insert(to, self.waiting.pop(k))

    def remove_waiting(self, k):
        self.waiting.pop(k)


class Page:
    _line_action = auto_page.AutoPage._line_action

    def __init__(self, n):
        self.w = type("W", (), {"auto": Auto(n), "status": lambda *_: None})()
        self.line = QTreeWidget()
        self.line.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.refresh()

    def refresh(self):
        chosen = {self.line.indexOfTopLevelItem(i) for i in self.line.selectedItems()}
        self.line.clear()
        for k, x in enumerate(self.w.auto.waiting):
            it = QTreeWidgetItem([x[1]])
            self.line.addTopLevelItem(it)
            it.setSelected(k in chosen)

    def pick(self, *ks):
        self.line.clearSelection()
        for k in ks:
            self.line.topLevelItem(k).setSelected(True)

    def names(self):
        return [x[1][3:] for x in self.w.auto.waiting]

    def picked(self):
        return sorted(self.line.indexOfTopLevelItem(i) for i in self.line.selectedItems())


p = Page(5)
p.pick(3)
p._line_action("up")
check("▲ Up: one place earlier", p.names() == ["0", "1", "3", "2", "4"], str(p.names()))
check("... still picked (press again to go on)", p.picked() == [2], str(p.picked()))
p._line_action("up")
p._line_action("up")
p._line_action("up")
check("... up to the top, not past it", p.names() == ["3", "0", "1", "2", "4"] and p.picked() == [0], str(p.names()))
p = Page(5)
p.pick(1, 2)
p._line_action("down")
check("▼ Down: several picked move together", p.names() == ["0", "3", "1", "2", "4"] and p.picked() == [2, 3],
      f"{p.names()} {p.picked()}")
p._line_action("down")
p._line_action("down")
check("... down to the end, not past it", p.names() == ["0", "3", "4", "1", "2"] and p.picked() == [3, 4],
      f"{p.names()} {p.picked()}")
finish()
