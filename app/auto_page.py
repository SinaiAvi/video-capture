"""Auto-download page (sidebar): see and change everything auto-download does.

  status      schedule (from Settings), paused or not, whether Chrome's extension is answering
  In Chrome   episode pages being tried right now (minimized / small window, how long): Stop one / everything
  Downloading aniplus downloads not finished yet: Pause / Resume / Cancel (pieces deleted, not fetched again)
  Line        episodes waiting (asked for by hand / whole seasons): remove (several at once), move to the top,
              up / down one place, add a page
  Shows       shows on auto-download (their next episodes are fetched by themselves): add, remove
  Recent      what happened: started downloads (server, quality) and failures (why)
"""

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QInputDialog, QLabel, QPushButton,
                               QScrollArea, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from anilist import STATUS_LABEL, title_of
from config import get as setting, in_schedule


def _ago(t: float) -> str:
    s = max(0, int(time.time() - t))
    return f"{s} s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h"


class AutoPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.w = window
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # the lists fit the width (no side scrolling)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("autoBody")
        body.setStyleSheet("QWidget#autoBody { background: transparent; }")
        scroll.setWidget(body)
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 8, 12)
        v.setSpacing(14)

        # status + main buttons
        card = self._card(v)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.RichText)
        card.addWidget(self.status)
        row = QHBoxLayout()
        self.pause_btn = self._btn(row, "Pause", self._toggle_pause)
        self._btn(row, "Stop everything", self._stop_all,
                  "Empty the line, close the pages being tried in Chrome and pause auto-download. Downloads "
                  "already running go on (cancel them below).")
        self.run_btn = self._btn(row, "Run now", self._run_now,
                                 "Fetch the next episodes of the auto shows now, whatever the schedule (for an hour)")
        self._btn(row, "Settings…", lambda: self.w.open_settings("Auto-download"), "Schedule hours, how many episodes ahead, how many at once")
        row.addStretch()
        card.addLayout(row)

        self.chrome = self._section(v, "In Chrome now", ["Episode", "Window", "For"])
        crow = QHBoxLayout()
        self._btn(crow, "Stop this one", self._stop_one, "Close its page in Chrome; nothing is downloaded from it")
        crow.addStretch()
        v.addLayout(crow)
        self.dls = self._section(v, "Downloading", ["Episode", "State", "Progress"])
        self.dls.setSelectionMode(QAbstractItemView.ExtendedSelection)
        drow = QHBoxLayout()
        self._btn(drow, "Pause", lambda: self._dl_action("pause"), "Downloaded pieces are kept")
        self._btn(drow, "Resume", lambda: self._dl_action("resume"))
        self._btn(drow, "Cancel download", lambda: self._dl_action("cancel"),
                  "Stop it, delete its pieces and don't fetch that episode again by itself")
        self._btn(drow, "Cancel all", lambda: self._dl_action("cancel_all"))
        drow.addStretch()
        v.addLayout(drow)
        self.line = self._section(v, "Waiting in line", ["Episode page", "Tries"])
        self.line.setSelectionMode(QAbstractItemView.ExtendedSelection)
        lrow = QHBoxLayout()
        self._btn(lrow, "Add an episode page…", self._add_page, "Paste an aniplus episode address")
        self._btn(lrow, "Move to the top", lambda: self._line_action("top"))
        self._btn(lrow, "▲ Up", lambda: self._line_action("up"), "Earlier in the line (several picked: together)")
        self._btn(lrow, "▼ Down", lambda: self._line_action("down"), "Later in the line")
        self._btn(lrow, "Remove", lambda: self._line_action("remove"))
        self._btn(lrow, "Clear the line", self._clear_line)
        lrow.addStretch()
        v.addLayout(lrow)
        tip = QLabel("Whole seasons: open a show page, right-click an episode → “Download the whole season "
                     "automatically”.")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        v.addWidget(tip)

        self.shows = self._section(v, "Shows on auto-download", ["Show", "Progress", "Next to fetch"])
        srow = QHBoxLayout()
        self._btn(srow, "Add a show…", self._add_show, "Shows on your list (Watching / Planned)")
        self._btn(srow, "Remove from auto-download", self._remove_show,
                  "Its new episodes aren't fetched by themselves any more (right-click a show for this too)")
        self.shows.setContextMenuPolicy(Qt.CustomContextMenu)
        self.shows.customContextMenuRequested.connect(self._shows_menu)
        self.shows.itemDoubleClicked.connect(lambda *_: self._open_show())
        self._btn(srow, "Show page", self._open_show)
        srow.addStretch()
        v.addLayout(srow)

        self.recent = self._section(v, "Recent", ["When", "Episode", "Result"])
        v.addStretch()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(2000)

    # ------------------------------------------------------------------ building blocks
    def _card(self, v) -> QVBoxLayout:
        f = QFrame()
        f.setObjectName("card")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(16, 12, 16, 12)
        v.addWidget(f)
        return lay

    def _btn(self, row, text, fn, tip="") -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(fn)
        if tip:
            b.setToolTip(tip)
        row.addWidget(b)
        return b

    def _section(self, v, title, cols) -> QTreeWidget:
        t = QLabel(title)
        t.setStyleSheet("font-size: 16px; font-weight: 700;")
        v.addWidget(t)
        tree = QTreeWidget()
        tree.setHeaderLabels(cols)
        tree.setRootIsDecorated(False)
        tree.setSelectionMode(QAbstractItemView.SingleSelection)
        tree.setMinimumHeight(110)
        tree.setMaximumHeight(260)
        from PySide6.QtWidgets import QHeaderView
        tree.header().setStretchLastSection(False)
        tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        tree.header().setSectionResizeMode(0, QHeaderView.Stretch)   # the name fits the window's width
        tree.setTextElideMode(Qt.ElideMiddle)
        v.addWidget(tree)
        return tree

    # ------------------------------------------------------------------ refresh
    def showEvent(self, ev):
        super().showEvent(ev)
        self.refresh()

    def refresh(self):
        if not self.isVisible():
            return
        auto, s = self.w.auto, self.w.m.settings
        if setting(s, "schedule_enabled"):
            win = f"{setting(s, 'schedule_from')}–{setting(s, 'schedule_to')}"
            sched = f"Schedule: <b>{win}</b> ({'now inside it' if in_schedule(s) else 'waiting for it'})"
        else:
            sched = "Schedule: <b>off</b> - auto shows are fetched any time (set hours in Settings)"
        if time.time() < auto.run_now_until:
            sched += " · <b>Run now</b> for another " + _ago(time.time() - (auto.run_now_until - time.time()))
        seen = self.w.m.server.extension_seen if self.w.m.server else 0
        chrome = (f"Chrome: <span style='color:{self.w.colors['success']}'>connected</span> (asked {_ago(seen)} ago)"
                  if seen and time.time() - seen < 120 else
                  ("Chrome: closed - it is started by itself when there is something to fetch"
                   if setting(s, "chrome_on_demand") else
                   f"Chrome: <span style='color:{self.w.colors['danger']}'>not answering</span> - open Chrome "
                   "(with the Video Capture extension)"))
        state = "<b>Paused</b>" if auto.paused() else "On"
        extra = []
        if auto.pace_text():
            extra.append(f"<span style='color:{self.w.colors['warn']}'>{auto.pace_text()}</span>")
        if auto.care.low:
            extra.append(f"<span style='color:{self.w.colors['danger']}'>Not fetching: {auto.care.low}</span>")
        if s.get("wake_task_at") and s.get("wake_pc"):
            extra.append(f"Wakes the PC at {s['wake_task_at']} and lets it sleep again after the line")
        if s.get("cleanup_mode") in ("recycle", "move"):
            extra.append("Watched episodes: " + ("to the Recycle Bin" if s["cleanup_mode"] == "recycle" else
                                                 f"moved to {s.get('cleanup_to')}")
                         + f" {s.get('cleanup_days', 7)} days after watching")
        self.status.setText(f"Auto-download: {state} · {sched}<br>{chrome} · "
                            f"{auto.pace()[0]} at once · keeps {auto.ahead()} next episodes ready"
                            + "".join("<br>" + x for x in extra))
        self.pause_btn.setText("Resume" if auto.paused() else "Pause")

        cj = sorted(auto.jobs.values(), key=lambda j: j["start"])
        self._fill(self.chrome, [[j["label"], "small window" if j.get("visible") else "minimized",
                                  _ago(j["start"])] for j in cj], data=[j["id"] for j in cj])
        import os
        dls = auto.downloads()
        st_name = {"queued": "waiting", "downloading": "downloading", "paused": "paused", "failed": "failed"}
        self._fill(self.dls, [[os.path.basename((it.get("job") or {}).get("output") or "") or
                               it.get("pageTitle") or it.get("pageUrl", ""),
                               st_name.get(it.get("job_state"), it.get("job_state") or ""),
                               it.get("status") or ""] for it in dls], data=[it["id"] for it in dls])
        self._fill(self.line, [[(w[1] + "  ·  " if w[1] else "") + w[0], str(w[3] if len(w) > 3 else 0)]
                               for w in auto.waiting])
        lib = self.w.lib
        rows = []
        cands = {}
        for mid, ep in auto.candidates():
            cands.setdefault(mid, []).append(ep)
        for mid in sorted(lib.auto_shows, key=lambda m: title_of(lib.media_for(m)) or ""):
            e = lib.entries.get(mid) or {}
            total = (e.get("media") or {}).get("episodes")
            nxt = cands.get(mid)
            rows.append([title_of(lib.media_for(mid)) or f"#{mid}",
                         f"{STATUS_LABEL.get(e.get('status'), '-')} · {e.get('progress') or 0}/{total or '?'}",
                         ", ".join(f"ep {x}" for x in nxt) if nxt else "nothing new out yet / all on this PC"])
        self._fill(self.shows, rows, data=sorted(lib.auto_shows, key=lambda m: title_of(lib.media_for(m)) or ""))
        self._fill(self.recent, [[time.strftime("%d/%m %H:%M", time.localtime(h["time"])), h["label"],
                                  ("✓ " if h["ok"] else "✗ ") + h["text"]] for h in auto.history])

    def _fill(self, tree, rows, data=None):
        keep = tree.currentIndex().row()
        chosen = {it.data(0, Qt.UserRole) for it in tree.selectedItems()} if data is not None else set()
        many = tree.selectionMode() == QAbstractItemView.ExtendedSelection
        if many and data is None:
            chosen = {tree.indexOfTopLevelItem(it) for it in tree.selectedItems()}
        tree.clear()
        for k, r in enumerate(rows):
            it = QTreeWidgetItem(r)
            for c, text in enumerate(r):
                it.setToolTip(c, text)
            if data is not None:
                it.setData(0, Qt.UserRole, data[k])
            tree.addTopLevelItem(it)
        if not rows:
            it = QTreeWidgetItem(["—"])
            it.setFlags(Qt.NoItemFlags)
            tree.addTopLevelItem(it)
        elif many and chosen:      # several picked: keep them picked across the 2 s refresh
            for k in range(tree.topLevelItemCount()):
                it = tree.topLevelItem(k)
                if (it.data(0, Qt.UserRole) if data is not None else k) in chosen:
                    it.setSelected(True)
        elif data is not None and chosen:
            for k in range(tree.topLevelItemCount()):
                if tree.topLevelItem(k).data(0, Qt.UserRole) in chosen:
                    tree.setCurrentItem(tree.topLevelItem(k))
        elif 0 <= keep < len(rows):
            tree.setCurrentItem(tree.topLevelItem(keep))

    # ------------------------------------------------------------------ actions
    def _toggle_pause(self):
        self.w.auto.set_paused(not self.w.auto.paused())
        self.refresh()

    def _run_now(self):
        self.w.auto.run_now()
        self.refresh()

    def _line_action(self, what):
        rows = sorted({self.line.indexOfTopLevelItem(it) for it in self.line.selectedItems()}, reverse=True)
        rows = [k for k in rows if 0 <= k < len(self.w.auto.waiting)]
        if not rows:
            return
        if what == "top":
            for n, k in enumerate(sorted(rows)):
                self.w.auto.move_waiting(k, n)
        elif what in ("up", "down"):
            # each picked one swaps with its neighbour (a block of picked ones moves together); they stay picked
            step = -1 if what == "up" else 1
            picked, n = set(rows), len(self.w.auto.waiting)
            for k in (sorted(rows) if step < 0 else sorted(rows, reverse=True)):
                t = k + step
                if 0 <= t < n and t not in picked:
                    self.w.auto.move_waiting(k, t)
                    picked.discard(k)
                    picked.add(t)
            self.line.clearSelection()
            self.refresh()
            for k in picked:
                it = self.line.topLevelItem(k)
                if it is not None:
                    it.setSelected(True)
            return
        else:
            for k in rows:          # from the end, so the numbers of the others don't change
                self.w.auto.remove_waiting(k)
            self.w.status(f"{len(rows)} removed from the line.")
        self.line.clearSelection()
        self.refresh()

    def _stop_one(self):
        it = self.chrome.currentItem()
        jid = it.data(0, Qt.UserRole) if it else None
        if jid:
            self.w.auto.stop_job(jid)
            self.w.status("Stopped - its page in Chrome closes within 30 s, nothing is downloaded from it.")
            self.refresh()

    def _stop_all(self):
        n = len(self.w.auto.waiting) + len(self.w.auto.jobs)
        self.w.auto.stop_all()
        self.w.status(f"Auto-download stopped and paused ({n} episodes dropped). Press Resume to go on.")
        self.refresh()

    def _dl_action(self, what):
        auto, m = self.w.auto, self.w.m
        dls = auto.downloads()
        if what == "cancel_all":
            pick = dls
        else:
            ids = {it.data(0, Qt.UserRole) for it in self.dls.selectedItems()}
            pick = [it for it in dls if it["id"] in ids]
        if not pick:
            self.w.status("Pick a download in the list first.")
            return
        if what == "pause":
            m.stop(pick)
        elif what == "resume":
            m.resume(pick)
        else:
            if what == "cancel_all" or len(pick) > 1:
                from PySide6.QtWidgets import QMessageBox
                if QMessageBox.question(self, "Cancel downloads", f"Cancel {len(pick)} downloads and delete what "
                                        "they downloaded so far?") != QMessageBox.Yes:
                    return
            for it in pick:
                auto.cancel_download(it)
            self.w.status(f"{len(pick)} download(s) cancelled - those episodes aren't fetched again by themselves.")
        self.refresh()

    def _clear_line(self):
        n = len(self.w.auto.waiting)
        self.w.auto.waiting.clear()
        self.w.status(f"Line emptied ({n} episodes).")
        self.refresh()

    def _add_page(self):
        url, ok = QInputDialog.getText(self, "Add an episode page", "aniplus episode address "
                                       "(https://aniplus.co/episode/…), or One Piece's on onepiece-nakama.com:")
        url = (url or "").strip()
        if ok and url:
            import nakama
            if "aniplus.co/episode/" not in url and not nakama.episode_of(url):
                self.w.status("That isn't an aniplus or onepiece-nakama.com episode address.")
                return
            msg = self.w.auto.try_now(url.split("?")[0])
            self.w.status(msg or "Added - it starts shortly.")
            self.refresh()

    def _add_show(self):
        lib = self.w.lib
        pick = [(title_of((e.get("media") or {})) or f"#{mid}", mid) for mid, e in lib.entries.items()
                if e.get("status") in ("CURRENT", "PLANNING", "PAUSED", "REPEATING") and mid not in lib.auto_shows]
        if not pick:
            self.w.status("Every show you're watching / planning is on auto-download already.")
            return
        pick.sort()
        name, ok = QInputDialog.getItem(self, "Add a show", "Fetch the next episodes of:", [n for n, _ in pick], 0,
                                        False)
        if ok and name:
            self.w.auto.turn_on(self, dict(pick)[name])
            self.refresh()

    def _selected_show(self):
        it = self.shows.currentItem()
        return it.data(0, Qt.UserRole) if it else None

    def _remove_show(self):
        mid = self._selected_show()
        if not mid:
            self.w.status("Select a show in \"Shows on auto-download\" first.")
            return
        name = self.shows.currentItem().text(0)
        self.w.lib.set_auto(mid, False)
        self.w.status(f"{name} is off auto-download.")
        self.refresh()

    def _shows_menu(self, pos):
        it = self.shows.itemAt(pos)
        if it is None or it.data(0, Qt.UserRole) is None:
            return
        self.shows.setCurrentItem(it)
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.addAction("Remove from auto-download", self._remove_show)
        menu.addAction("Show page", self._open_show)
        menu.exec(self.shows.viewport().mapToGlobal(pos))

    def _open_show(self):
        mid = self._selected_show()
        if mid and getattr(self.w, "library_page", None):
            self.w.library_page.open_show(mid)
