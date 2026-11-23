"""Library page: the user's AniList list on the PC, with Watch next / Play / progress controls,
plus the dialogs to match an aniplus show to AniList and to set progress."""

import os
import time
import webbrowser

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QButtonGroup, QDialog, QDialogButtonBox, QFrame, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QPushButton, QSpinBox, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
                               QComboBox)

import anilist
import theme
from anilist import STATUS_LABEL, title_of

MID_ROLE = Qt.UserRole
GROUP_ROLE = Qt.UserRole + 1
ACTION_ROLE = Qt.UserRole + 2
FILTERS = [("LOCAL", "On this PC"), ("TRAKT", "TV & Movies"), ("CURRENT", "Watching"), ("PLANNING", "Planned"), ("COMPLETED", "Completed"), ("PAUSED", "Paused"),
           ("DROPPED", "Dropped"), ("ALL", "All")]


class LibraryPage(QWidget):
    """window: the MainWindow (gives .lib, .m, .colors, .status(), .play_file())."""

    def __init__(self, window):
        super().__init__()
        self.w = window
        self.filter = "CURRENT"
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)

        # account row
        self.account = QFrame()
        self.account.setObjectName("card")
        ah = QHBoxLayout(self.account)
        ah.setContentsMargins(14, 10, 14, 10)
        self.account_text = QLabel()
        self.account_text.setWordWrap(True)
        ah.addWidget(self.account_text, 1)
        self.client_id = QLineEdit()
        self.client_id.setPlaceholderText("AniList Client ID")
        self.client_id.setFixedWidth(150)
        ah.addWidget(self.client_id)
        self.sign_in_btn = QPushButton("Sign in with AniList")
        self.sign_in_btn.setObjectName("primary")
        self.sign_in_btn.clicked.connect(self.sign_in)
        self.sync_btn = QPushButton("Sync now")
        self.sync_btn.clicked.connect(lambda: self.w.lib.sync())
        self.sign_out_btn = QPushButton("Sign out")
        self.sign_out_btn.clicked.connect(self.sign_out)
        for b in (self.sign_in_btn, self.sync_btn, self.sign_out_btn):
            b.setCursor(Qt.PointingHandCursor)
            ah.addWidget(b)
        v.addWidget(self.account)
        self.trakt_card = QFrame()
        self.trakt_card.setObjectName("card")
        th = QHBoxLayout(self.trakt_card)
        th.setContentsMargins(14, 8, 14, 8)
        self.trakt_text = QLabel()
        self.trakt_text.setWordWrap(True)
        th.addWidget(self.trakt_text, 1)
        self.trakt_btn = QPushButton()
        self.trakt_btn.setCursor(Qt.PointingHandCursor)
        self.trakt_btn.clicked.connect(self.trakt_button)
        th.addWidget(self.trakt_btn)
        v.addWidget(self.trakt_card)

        # "match these shows" banner
        self.unmatched_box = QFrame()
        self.unmatched_box.setObjectName("card")
        self.unmatched_layout = QVBoxLayout(self.unmatched_box)
        self.unmatched_layout.setContentsMargins(14, 10, 14, 10)
        v.addWidget(self.unmatched_box)

        # filters + row actions
        bar = QHBoxLayout()
        self.filter_group = QButtonGroup(self)
        self.filter_buttons = {}
        for key, label in FILTERS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setObjectName("chip")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.set_filter(k))
            self.filter_group.addButton(b)
            self.filter_buttons[key] = b
            bar.addWidget(b)
        self.filter_buttons["CURRENT"].setChecked(True)
        bar.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter…")
        self.search.setFixedWidth(170)
        self.search.textChanged.connect(lambda _: self.refresh())
        bar.addWidget(self.search)
        v.addLayout(bar)

        # folder bar (only in "On this PC")
        self.folder_bar = QWidget()
        fb = QHBoxLayout(self.folder_bar)
        fb.setContentsMargins(0, 0, 0, 0)
        self.folder_label = QLabel()
        self.folder_label.setWordWrap(True)
        fb.addWidget(self.folder_label, 1)
        for label, fn in (("Add folder…", self.add_folder), ("Remove folder…", self.remove_folder),
                          ("Rescan", lambda: self.w.lib.rescan())):
            b = QPushButton(label)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(fn)
            fb.addWidget(b)
        v.addWidget(self.folder_bar)
        self.folder_bar.hide()

        actions = QHBoxLayout()
        actions.setSpacing(2)
        self.action_buttons = {}
        for key, label, ic, tip in [
            ("next", "Watch next", "globe", "Open the next episode on aniplus (or play it if downloaded)"),
            ("play", "Play downloaded", "play", "Play the next downloaded episode in the built-in player"),
            ("minus", "−1", "minus", "One episode less"),
            ("plus", "+1", "add", "One more episode watched"),
            ("set", "Set progress…", "edit", "Type the last episode you watched, or change the status"),
            ("add", "Add show…", "add", "Search AniList and add a show to your list"),
        ]:
            b = QToolButton()
            b.setObjectName("action")
            b.setText(label)
            b.setToolTip(tip)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.do(k))
            b.icon_name = ic
            actions.addWidget(b)
            self.action_buttons[key] = b
        actions.addStretch()
        v.addLayout(actions)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["Title", "Progress", "Status", "Downloaded", "Next"])
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(16)
        self.tree.setUniformRowHeights(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setSortingEnabled(False)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        for i, wdt in enumerate([360, 90, 100, 120, 200]):
            self.tree.setColumnWidth(i, wdt)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.itemDoubleClicked.connect(self._double_click)
        self.collapsed: set = set()  # groups the user folded (all start open)
        self.opened: set = set()     # "On this PC" shows the user opened (they start folded)
        self.tree.itemCollapsed.connect(lambda it: (self.collapsed.add(it.data(0, GROUP_ROLE)),
                                                    self.opened.discard(it.data(0, GROUP_ROLE))))
        self.tree.itemExpanded.connect(lambda it: (self.collapsed.discard(it.data(0, GROUP_ROLE)),
                                                   self.opened.add(it.data(0, GROUP_ROLE))))
        self.tree.itemSelectionChanged.connect(self._update_actions)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        v.addWidget(self.tree, 1)
        self.empty = QLabel()
        self.empty.setObjectName("emptyText")
        self.empty.setAlignment(Qt.AlignCenter)
        v.addWidget(self.empty)

        self.recolor()
        self.refresh()
        # keep "synced N min ago" fresh
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._update_account)
        self._clock.start(30_000)

    # ------------------------------------------------------------------ look
    def recolor(self):
        c = self.w.colors
        for b in self.action_buttons.values():
            b.setIcon(theme.icon(b.icon_name, c["text"], 18))
        self.setStyleSheet(f"""
            QFrame#card {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px; }}
            QPushButton#chip {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 14px;
                                padding: 4px 14px; }}
            QPushButton#chip:checked {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; }}
            QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; border-radius: 8px;
                                   padding: 6px 14px; font-weight: 600; }}
        """)

    # ------------------------------------------------------------------ data -> widgets
    def refresh(self):
        """One group per franchise (from AniList's relation graph): seasons, movies and OVAs in watch
        order, plus smart rows for seasons that aren't on the list."""
        self._update_account()
        self._update_unmatched()
        lib = self.w.lib
        selected = self.current_id()
        downloaded = lib.downloaded(self.w.m.items)
        text = self.search.text().strip().lower()
        c = self.w.colors
        self.tree.clear()
        groups = []
        self.folder_bar.setVisible(self.filter == "LOCAL")
        if self.filter == "TRAKT":
            self._fill_trakt(text)
            self._update_actions()
            return
        if self.filter == "LOCAL":
            self._fill_local(text)
            self._update_actions()
            return
        for g in lib.groups():
            entries = [(it, lib.entries.get(it["id"]) or {}) for it in g["items"]]
            match = [(it, e) for it, e in entries if self._status_ok(e.get("status"))]
            if text:
                names = " ".join([g["title"]] + [" ".join(v for v in it["title"].values() if v) for it, _ in entries])
                if text not in names.lower():
                    continue
            if not match and not (self.filter == "CURRENT" and g["new_season"]):
                continue
            recent = max((e.get("updatedAt") or 0) for _, e in entries) if entries else 0
            groups.append((-int(g["new_season"]), -recent, g, match))
        groups.sort(key=lambda x: (x[0], x[1]))
        for _, _, g, match in groups:
            parent = QTreeWidgetItem([g["title"], f"{len(g['items'])} on list", "", "", ""])
            parent.setData(0, GROUP_ROLE, g["id"])
            f = parent.font(0)
            f.setBold(True)
            parent.setFont(0, f)
            if g["next_missing"]:
                nxt = g["next_missing"][0]
                if g["new_season"]:
                    parent.setText(4, f"New: {nxt['label']} is out")
                    parent.setForeground(4, QColor(c["success"]))
                else:
                    parent.setText(4, f"{nxt['label']} {_release(nxt)}")
                    parent.setForeground(4, QColor(c["muted"]))
            self.tree.addTopLevelItem(parent)
            for it, e in match:
                parent.addChild(self._entry_row(it, e, downloaded.get(it["id"], {}), selected))
            if g["earlier_missing"] and self.filter in ("ALL", "CURRENT", "COMPLETED"):
                labels = ", ".join(m["label"] for m in g["earlier_missing"])
                row = QTreeWidgetItem([f"Not on your list: {labels}", "", "", "", "Mark as watched…"])
                row.setData(0, ACTION_ROLE, ("earlier", [m["id"] for m in g["earlier_missing"]]))
                row.setToolTip(0, "Double-click to mark these earlier seasons as watched (Completed)")
                row.setForeground(0, QColor(c["muted"]))
                row.setForeground(4, QColor(c["accent"]))
                parent.addChild(row)
            if self.filter in ("ALL", "CURRENT", "PLANNING"):
                for m in g["next_missing"][:2]:
                    name = m["title"].get("english") or m["title"].get("romaji") or ""
                    row = QTreeWidgetItem([f"{m['label']}  ·  {name}", "", _release(m), "", "Add to list"])
                    row.setData(0, ACTION_ROLE, ("add", m["id"]))
                    row.setToolTip(0, "Double-click to add it to your list (Planned)")
                    row.setForeground(0, QColor(c["muted"]))
                    row.setForeground(4, QColor(c["accent"]))
                    parent.addChild(row)
            parent.setExpanded(bool(text) or g["id"] not in self.collapsed)
        if not lib.signed_in and not lib.entries:
            self.empty.setText("Sign in with AniList to see your list here - the same list as on your phone.")
        elif not groups:
            self.empty.setText("Nothing here." if lib.entries else "Your AniList list is empty.")
        self.empty.setVisible(not groups)
        self._update_actions()

    def _status_ok(self, st) -> bool:
        return self.filter == "ALL" or st == self.filter or (self.filter == "CURRENT" and st == "REPEATING")

    def _entry_row(self, it: dict, e: dict, dl: dict, selected) -> QTreeWidgetItem:
        c = self.w.colors
        lib = self.w.lib
        mid = it["id"]
        m = e.get("media") or {}
        total = m.get("episodes")
        prog = e.get("progress") or 0
        nxt = prog + 1
        aired = (m.get("nextAiringEpisode") or {}).get("episode")
        if total and prog >= total:
            nxt_text = "Finished"
        elif aired and nxt >= aired:
            nxt_text = f"Ep {nxt} airs " + _when((m.get("nextAiringEpisode") or {}).get("airingAt"))
        else:
            nxt_text = f"Ep {nxt}" + ("  ·  downloaded" if nxt in dl else "")
        dl_text = f"{len(dl)} ep" + ("s" if len(dl) != 1 else "") if dl else ""
        title = title_of(m)
        row = QTreeWidgetItem([f"{it['label']}  ·  {title}", f"{prog} / {total or '?'}",
                               STATUS_LABEL.get(e.get("status"), "-"), dl_text, nxt_text])
        row.setData(0, MID_ROLE, mid)
        row.setToolTip(0, title)
        if str(mid) in lib.pending:
            row.setForeground(1, QColor(c["warn"]))
            row.setToolTip(1, "Not saved to AniList yet - will retry")
        if nxt in dl:
            row.setForeground(4, QColor(c["success"]))
        if mid == selected:
            row.setSelected(True)
        return row

    def _update_account(self):
        lib = self.w.lib
        c = self.w.colors
        if lib.signed_in:
            ago = _ago(lib.last_sync) if lib.last_sync else "not yet"
            state = {"syncing": "Syncing…", "error": lib.error}.get(lib.state, f"Synced {ago}")
            color = c["danger"] if lib.state == "error" else c["muted"]
            self.account_text.setText(f"<b>{lib.user['name']}</b> on AniList &nbsp;·&nbsp; "
                                      f"<span style='color:{color}'>{state}</span>")
        else:
            msg = f"<br><span style='color:{c['danger']}'>{lib.error}</span>" if lib.error else ""
            self.account_text.setText("<b>Sign in with AniList</b> to see and update your list here - the same list "
                                      "as on your phone. Episodes you watch on aniplus are marked automatically."
                                      + msg)
        need_id = not lib.signed_in and not lib.client_id
        self.client_id.setVisible(need_id)
        self.sign_in_btn.setVisible(not lib.signed_in)
        self.sync_btn.setVisible(lib.signed_in)
        self.sync_btn.setEnabled(lib.state != "syncing")
        self.sign_out_btn.setVisible(lib.signed_in)
        if not lib.trakt_client_id:
            self.trakt_card.hide()
        else:
            self.trakt_card.show()
            if lib.trakt_signed_in:
                state = {"syncing": "Syncing…", "error": lib.trakt_error}.get(lib.trakt_state, "connected")
                waiting = f" · {len(lib.trakt_pending)} not sent yet" if lib.trakt_pending else ""
                self.trakt_text.setText(f"<b>Trakt</b> (TV & movies) &nbsp;·&nbsp; {lib.trakt_user.get('name')} "
                                        f"&nbsp;·&nbsp; <span style='color:{c['muted']}'>{state}{waiting}</span>")
                self.trakt_btn.setText("Disconnect")
            else:
                err = f"<br><span style='color:{c['danger']}'>{lib.trakt_error}</span>" if lib.trakt_error else ""
                self.trakt_text.setText("<b>Trakt</b> (TV & movies that aren't anime): connect to have episodes "
                                        "and movies you watch on other sites marked automatically." + err)
                self.trakt_btn.setText("Connect Trakt")

    def _update_unmatched(self):
        lay = self.unmatched_layout
        while lay.count():
            w = lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        items = list(self.w.lib.unmatched.items())
        self.unmatched_box.setVisible(bool(items))
        if not items:
            return
        title = QLabel("<b>Match these aniplus shows to AniList</b> (once - after that, watched episodes are "
                       "marked automatically)")
        title.setWordWrap(True)
        lay.addWidget(title)
        for key, u in items[:6]:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            eps = ", ".join(str(x) for x in sorted(u.get("episodes") or []))
            if u.get("kind") == "movie":
                h.addWidget(QLabel(f"{u['series']}  ·  movie"), 1)
            else:
                h.addWidget(QLabel(f"{u['series']}  ·  season {u['season']}  ·  watched ep {eps}"), 1)
            b = QPushButton("Match…")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, uu=u: self.match_dialog(uu["series"], uu["season"], uu.get("kind", "episode")))
            h.addWidget(b)
            lay.addWidget(row)

    def _double_click(self, row, _col=0):
        action = row.data(0, ACTION_ROLE)
        lib = self.w.lib
        if action and action[0] == "earlier":
            ids = action[1]
            names = "\n".join(title_of(lib.media_for(i)) for i in ids)
            if QMessageBox.question(self, "Mark as watched",
                                    "Mark these as watched (Completed) on AniList?\n\n" + names) == QMessageBox.Yes:
                lib.mark_completed(ids)
                self.w.status(f"Marked {len(ids)} earlier season(s) as watched")
        elif action and action[0] == "play":
            self._play_local(*action[1:])
        elif action and action[0] == "trakt":
            webbrowser.open(f"https://trakt.tv/shows/{action[1]}")
        elif action and action[0] == "add":
            m = lib.media_for(action[1])
            lib.set_progress(action[1], 0, "PLANNING", m)
            self.w.status(f"Added {title_of(m)} to your list (Planned)")
        elif row.data(0, MID_ROLE):
            self.do("next")
        else:
            row.setExpanded(not row.isExpanded())

    def current_id(self) -> int | None:
        rows = self.tree.selectedItems()
        return rows[0].data(0, MID_ROLE) if rows else None

    def _update_actions(self):
        has = self.current_id() is not None
        for k, b in self.action_buttons.items():
            b.setEnabled(k == "add" or has)
        if has:
            mid = self.current_id()
            dl = self.w.lib.downloaded(self.w.m.items).get(mid, {})
            self.action_buttons["play"].setEnabled(bool(dl))

    def set_filter(self, key: str):
        self.filter = key
        self.filter_buttons[key].setChecked(True)
        self.refresh()

    # ------------------------------------------------------------------ actions
    def sign_in(self):
        lib = self.w.lib
        cid = lib.client_id or self.client_id.text().strip()
        if not cid.isdigit():
            QMessageBox.information(self, "AniList Client ID", "Paste the AniList Client ID (a number) first.\n"
                                    "It is shown at anilist.co/settings/developer next to your 'Anime Tracker' "
                                    "client.")
            return
        if cid != lib.client_id:
            lib.client_id = cid
            self.w.m.settings["anilist_client_id"] = cid
            self.w.m.save_settings()
        try:
            anilist.register_link_handler(anilist.own_command())
        except OSError as e:
            QMessageBox.warning(self, "Sign-in", f"Windows did not allow registering the sign-in link: {e}")
            return
        webbrowser.open(anilist.authorize_url(cid))
        self.w.status("Approve Anime Tracker on the AniList page; you'll come back here signed in. "
                      "(If the browser asks to open Video Capture, allow it.)")

    def sign_out(self):
        if QMessageBox.question(self, "Sign out", "Sign out of AniList on this PC?\nYour AniList list is not "
                                                  "changed.") == QMessageBox.Yes:
            self.w.lib.sign_out()

    def do(self, key: str):
        lib = self.w.lib
        if key == "add":
            d = MatchDialog(self, lib, "", None, title="Add a show to your list")
            if d.exec() and d.chosen:
                lib.set_progress(d.chosen["id"], 0, "PLANNING", d.chosen)
            return
        mid = self.current_id()
        if mid is None:
            return
        e = lib.entries.get(mid) or {}
        prog = e.get("progress") or 0
        if key == "plus":
            lib.set_progress(mid, prog + 1)
        elif key == "minus":
            lib.set_progress(mid, prog - 1)
        elif key == "set":
            d = ProgressDialog(self, e)
            if d.exec():
                lib.set_progress(mid, d.value(), d.status())
        elif key in ("next", "play"):
            dl = lib.downloaded(self.w.m.items).get(mid, {})
            nxt = prog + 1
            if key == "play" or nxt in dl:
                ep = nxt if nxt in dl else (min((x for x in dl if x > prog), default=None) or max(dl))
                self.w.play_file(dl[ep], mid, ep)
            else:
                self.w.status(f"Finding episode {nxt} on aniplus…")

                def opened(url, message):
                    webbrowser.open(url)
                    self.w.status(message or f"Opened episode {nxt} on aniplus - it's marked watched when you "
                                             "reach the end.")
                lib.watch_link(mid, nxt, opened)

    def _menu(self, pos):
        if self.current_id() is None:
            return
        menu = QMenu(self)
        for key in ("next", "play", "plus", "minus", "set"):
            b = self.action_buttons[key]
            if b.isEnabled():
                menu.addAction(b.icon(), b.text(), lambda k=key: self.do(k))
        mid = self.current_id()
        m = (self.w.lib.entries.get(mid) or {}).get("media") or {}
        menu.addSeparator()
        menu.addAction("Open on AniList", lambda: webbrowser.open(f"https://anilist.co/anime/{mid}"))
        if m:
            menu.addAction("Search on aniplus", lambda: webbrowser.open(self.w.lib.episode_url(mid, 10 ** 6)))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def match_dialog(self, series: str, season, kind: str = "episode"):
        d = MatchDialog(self, self.w.lib, series, season, movie=(kind == "movie"))
        if d.exec() and d.chosen:
            if d.chosen.get("_trakt"):
                self.w.lib.match_trakt(series, season, d.chosen)
                self.w.status(f"Matched '{series}' to {d.chosen['title']} on Trakt")
            else:
                self.w.lib.match(series, season, d.chosen)
                self.w.status(f"Matched '{series}' season {season} to {title_of(d.chosen)}")

    # ------------------------------------------------------------------ Trakt
    def trakt_button(self):
        lib = self.w.lib
        if lib.trakt_signed_in:
            if QMessageBox.question(self, "Disconnect Trakt", "Disconnect Trakt on this PC?\nYour Trakt history is not "
                                                              "changed.") == QMessageBox.Yes:
                lib.trakt_sign_out()
            return
        TraktConnectDialog(self, lib).exec()

    # ------------------------------------------------------------------ videos on this PC
    def add_folder(self):
        from PySide6.QtWidgets import QFileDialog
        f = QFileDialog.getExistingDirectory(self, "Add a video folder")
        if f:
            self.w.lib.set_folders(self.w.lib.local_folders + [f])
            self.w.status(f"Scanning {f}…")

    def remove_folder(self):
        lib = self.w.lib
        if not lib.local_folders:
            return
        from PySide6.QtWidgets import QInputDialog
        f, ok = QInputDialog.getItem(self, "Remove folder", "Stop showing videos from:", lib.local_folders, 0, False)
        if ok and f:
            lib.set_folders([x for x in lib.local_folders if x != f])

    def _fill_local(self, text: str):
        import os
        from library import show_key
        lib = self.w.lib
        c = self.w.colors
        self.tree.clear()
        folders = lib.local_folders
        self.folder_label.setText("Folders: " + ("  ·  ".join(folders) if folders else
                                                   "none yet - add the folders where your TV shows and movies are."))
        files = [f for f in lib.local_files if not text or text in f["title"].lower() or text in f["name"].lower()]

        def prog_text(path):
            pr = lib.progress_of(path)
            if pr.get("watched"):
                return "✓ watched"
            pos, dur = pr.get("pos") or 0, pr.get("dur") or 0
            return f"{_clock(pos)} / {_clock(dur)}" if pos > 5 and dur else ""

        def file_row(f, label):
            pr = lib.progress_of(f["path"])
            row = QTreeWidgetItem([label, prog_text(f["path"]), pr.get("player", "") if pr.get("pos") else "",
                                   _size(f["size"]), "Resume" if (pr.get("pos") or 0) > 60 and not pr.get("watched")
                                   else ("" if pr.get("watched") else "Play")])
            row.setData(0, ACTION_ROLE, ("play", f["path"], f["series"], f["season"], f["episode"], f["title"]))
            row.setToolTip(0, f["path"])
            if pr.get("watched"):
                row.setForeground(1, QColor(c["success"]))
            return row

        by_path = {f["path"]: f for f in files}
        cont = [by_path[pth] for pth in lib.continue_watching() if pth in by_path]
        if cont:
            g = QTreeWidgetItem(["Continue watching", "", "", "", ""])
            g.setFont(0, _bold(g.font(0)))
            for f in cont[:10]:
                g.addChild(file_row(f, f["title"]))
            self.tree.addTopLevelItem(g)
            g.setExpanded(True)
        shows: dict[str, list] = {}
        movies = []
        for f in files:
            (shows.setdefault(f["series"], []) if f["series"] else movies).append(f)
        for name in sorted(shows, key=str.lower):
            eps = sorted(shows[name], key=lambda f: (f["season"], f["episode"]))
            g = QTreeWidgetItem([name, f"{sum(1 for f in eps if lib.progress_of(f['path']).get('watched'))} / "
                                       f"{len(eps)} watched", "", "", ""])
            g.setFont(0, _bold(g.font(0)))
            g.setData(0, GROUP_ROLE, "local|" + name)
            where = ("AniList" if lib.map.get(show_key(name, eps[0]["season"])) else
                     "Trakt" if lib.trakt_map.get(show_key(name, eps[0]["season"])) else "")
            g.setText(2, f"→ {where}" if where else "")
            nxt = next((f for f in eps if not lib.progress_of(f["path"]).get("watched")), None)
            if nxt:
                g.setText(4, f"Next: S{nxt['season']:02d}E{nxt['episode']:02d}")
            for f in eps:
                g.addChild(file_row(f, f"S{f['season']:02d}E{f['episode']:02d}  ·  {f['name']}"))
            self.tree.addTopLevelItem(g)
            g.setExpanded("local|" + name in self.opened or bool(text))
        if movies:
            g = QTreeWidgetItem([f"Movies ({len(movies)})", "", "", "", ""])
            g.setFont(0, _bold(g.font(0)))
            for f in sorted(movies, key=lambda f: f["title"].lower()):
                g.addChild(file_row(f, f"{f['title']}" + (f" ({f['year']})" if f.get("year") else "")))
            self.tree.addTopLevelItem(g)
            g.setExpanded(True)
        empty = not files
        self.empty.setText("Add a folder to see your own TV shows and movies here. Videos you play in VLC or other "
                           "players are followed too." if not folders else "No videos found in these folders.")
        self.empty.setVisible(empty)

    def _play_local(self, path, series, season, episode, title):
        from library import show_key
        lib = self.w.lib
        mid = lib.map.get(show_key(series, season)) if series else None
        if mid:
            self.w.play_file(path, mid, episode)
        else:
            self.w.play_file(path, None, None, "", title)

    def _fill_trakt(self, text: str):
        lib = self.w.lib
        c = self.w.colors
        self.tree.clear()
        if not lib.trakt_signed_in:
            self.empty.setText("Connect Trakt (above) to see the TV shows you're watching that aren't anime.")
            self.empty.setVisible(True)
            return
        rows = 0
        for sh in lib.trakt_shows:
            if text and text not in (sh.get("title") or "").lower():
                continue
            nxt = sh.get("next")
            nxt_text = f"S{nxt['season']:02d}E{nxt['number']:02d}" + (f" · {nxt['title']}" if nxt.get("title") else "") \
                if nxt and nxt.get("season") is not None else "Up to date"
            row = QTreeWidgetItem([f"{sh['title']} ({sh.get('year') or '?'})",
                                   f"{sh.get('completed') or 0} / {sh.get('aired') or '?'}",
                                   {"returning series": "Airing", "ended": "Ended", "canceled": "Canceled"}.get(
                                       sh.get("status") or "", sh.get("status") or ""), "", nxt_text])
            row.setData(0, ACTION_ROLE, ("trakt", sh.get("slug")))
            row.setToolTip(0, "Double-click to open on Trakt")
            if not nxt:
                row.setForeground(4, QColor(c["muted"]))
            self.tree.addTopLevelItem(row)
            rows += 1
        self.empty.setText("No shows watched on Trakt yet." if not rows else "")
        self.empty.setVisible(not rows)


class MatchDialog(QDialog):
    """Pick an AniList entry: suggestions from the user's list first, then AniList search."""

    def __init__(self, parent, lib, series: str, season: int | None, title: str = "", movie: bool = False):
        super().__init__(parent)
        self.lib = lib
        self.movie = movie
        self.chosen = None
        self.setWindowTitle(title or "Match to AniList")
        self.resize(560, 520)
        v = QVBoxLayout(self)
        if series:
            trakt_note = " Not anime? Pick a <b>Trakt</b> result (TV & movies)." if lib.trakt_signed_in else ""
            what = f"<b>{series}</b>" + ("" if movie else f" &nbsp;season {season}")
            info = QLabel(f"Which entry is {what}?<br><span style='color:gray'>Anime: pick the AniList entry (each "
                          f"season is its own entry).{trakt_note} You only do this once.</span>")
            info.setWordWrap(True)
            v.addWidget(info)
        h = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("Search AniList (English or Japanese title)…")
        self.query.returnPressed.connect(self.run_search)
        h.addWidget(self.query, 1)
        go = QPushButton("Search")
        go.clicked.connect(self.run_search)
        h.addWidget(go)
        if lib.trakt_client_id:
            tg = QPushButton("Search Trakt (TV & movies)")
            tg.clicked.connect(self.run_trakt_search)
            h.addWidget(tg)
        v.addLayout(h)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda *_: self.accept_choice())
        v.addWidget(self.list, 1)
        self.note = QLabel()
        self.note.setObjectName("muted")
        v.addWidget(self.note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept_choice)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self._poll = QTimer(self)
        self._poll.timeout.connect(lib.poll)
        self._poll.start(100)
        if series:
            for m in lib.suggestions(series, season or 1):
                self._add(m, "on your list")
            import titles_he
            guesses = titles_he.english_guesses(series)
            if guesses:
                self.query.setText(guesses[0] + ("" if (season or 1) == 1 else f" season {season}"))
                self.run_search()
            elif not self.list.count():
                self.note.setText("Type the English or Japanese name and press Search.")
            if lib.trakt_client_id and (movie or not guesses):
                self.query.setText(self.query.text() or series)
                self.run_trakt_search()

    def _add(self, m: dict, where: str):
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole).get("id") == m["id"]:
                return
        bits = [m.get("format") or "", str(m.get("seasonYear") or ""),
                f"{m['episodes']} eps" if m.get("episodes") else ""]
        it = QListWidgetItem(f"{title_of(m)}    ({' · '.join(b for b in bits if b)})   — {where}")
        it.setData(Qt.UserRole, m)
        self.list.addItem(it)
        if self.list.count() == 1:
            self.list.setCurrentRow(0)

    def run_search(self):
        text = self.query.text().strip()
        if not text:
            return
        self.note.setText("Searching…")

        def done(result, err):
            if err:
                self.note.setText(f"Search failed: {err}")
                return
            for m in result or []:
                self._add(m, "AniList")
            self.note.setText("" if result else "No results - try another name.")
        self.lib.search(text, done)

    def run_trakt_search(self):
        text = self.query.text().strip()
        if not text:
            return
        self.note.setText("Searching Trakt…")

        def done(result, err):
            if err:
                self.note.setText(f"Trakt search failed: {err}")
                return
            for r in result or []:
                r = dict(r, _trakt=True)
                it = QListWidgetItem(f"{r['title']}    ({r['kind']} · {r.get('year') or '?'})   — Trakt")
                it.setData(Qt.UserRole, r)
                self.list.addItem(it)
                if self.list.count() == 1:
                    self.list.setCurrentRow(0)
            self.note.setText("" if result else "No Trakt results - try the English name.")
        self.lib.trakt_search(text, done, "movie" if self.movie else "show,movie")

    def accept_choice(self):
        it = self.list.currentItem()
        if it:
            self.chosen = it.data(Qt.UserRole)
            self.accept()


class TraktConnectDialog(QDialog):
    """Shows the Trakt code; the user enters it at trakt.tv/activate; we poll until approved."""

    def __init__(self, parent, lib):
        super().__init__(parent)
        self.lib = lib
        self.setWindowTitle("Connect Trakt")
        self.resize(460, 240)
        v = QVBoxLayout(self)
        self.text = QLabel("Getting a code from Trakt…")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.text)
        self.open_btn = QPushButton("Open trakt.tv/activate")
        self.open_btn.setEnabled(False)
        v.addWidget(self.open_btn)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.device = None
        self._pump = QTimer(self)
        self._pump.timeout.connect(lib.poll)
        self._pump.start(100)
        self._ask = QTimer(self)
        self._ask.timeout.connect(self._poll_token)
        lib.trakt_start(self._got_code)

    def _got_code(self, info, err):
        if err or not info:
            self.text.setText(f"Could not reach Trakt: {err}")
            return
        self.device = info
        url = info.get("verification_url") or "https://trakt.tv/activate"
        self.text.setText(f"1. Open <b>{url}</b> (button below) and sign in to Trakt.<br>"
                          f"2. Enter this code: <span style='font-size:20pt; font-weight:700'>{info['user_code']}</span>"
                          f"<br>3. Approve. This window closes by itself.")
        self.open_btn.setEnabled(True)
        self.open_btn.clicked.connect(lambda: webbrowser.open(url))
        QApplication.clipboard().setText(info["user_code"])
        self._ask.start(max(5, int(info.get("interval") or 5)) * 1000)

    def _poll_token(self):
        if not self.device or getattr(self, "_asking", False):
            return
        self._asking = True

        def done(ok, err):
            self._asking = False
            if err:
                self._ask.stop()
                self.text.setText(f"Trakt sign-in failed: {err}")
            elif ok:
                self._ask.stop()
                self.accept()
        self.lib.trakt_poll(self.device["device_code"], done)


class ProgressDialog(QDialog):
    def __init__(self, parent, entry: dict):
        super().__init__(parent)
        m = entry.get("media") or {}
        self.setWindowTitle("Set progress")
        v = QVBoxLayout(self)
        v.addWidget(QLabel(f"<b>{title_of(m)}</b>"))
        h = QHBoxLayout()
        h.addWidget(QLabel("Watched up to episode"))
        self.spin = QSpinBox()
        self.spin.setRange(0, m.get("episodes") or 9999)
        self.spin.setValue(entry.get("progress") or 0)
        h.addWidget(self.spin)
        h.addWidget(QLabel(f"of {m.get('episodes') or '?'}"))
        v.addLayout(h)
        h2 = QHBoxLayout()
        h2.addWidget(QLabel("Status"))
        self.combo = QComboBox()
        self.combo.addItem("Automatic", None)
        for k in ("CURRENT", "PLANNING", "COMPLETED", "PAUSED", "DROPPED"):
            self.combo.addItem(STATUS_LABEL[k], k)
        h2.addWidget(self.combo, 1)
        v.addLayout(h2)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def value(self) -> int:
        return self.spin.value()

    def status(self):
        return self.combo.currentData()


def _clock(sec: float) -> str:
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def _size(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def _bold(font):
    font.setBold(True)
    return font


def _release(m: dict) -> str:
    return {"NOT_YET_RELEASED": "announced" + (f" {m['year']}" if m.get("year") else ""),
            "RELEASING": "airing now", "FINISHED": "out"}.get(m.get("status"), "")


def _ago(t: float) -> str:
    s = max(0, time.time() - t)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return time.strftime("%d/%m %H:%M", time.localtime(t))


def _when(ts) -> str:
    if not ts:
        return "soon"
    d = ts - time.time()
    if d < 0:
        return "now"
    if d < 86400:
        return f"in {int(d // 3600)} h"
    return f"in {int(d // 86400)} days"
