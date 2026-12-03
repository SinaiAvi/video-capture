"""Library page: the user's AniList list on the PC, with Watch next / Play / progress controls,
plus the dialogs to match an aniplus show to AniList and to set progress."""

import os
import time
import webbrowser

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QButtonGroup, QDialog, QDialogButtonBox, QFrame, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QPushButton, QSpinBox, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
                               QComboBox)

import anilist
import theme
from anilist import STATUS_LABEL, title_of
from library import show_key

MID_ROLE = Qt.UserRole
GROUP_ROLE = Qt.UserRole + 1
ACTION_ROLE = Qt.UserRole + 2
OPEN_ROLE = Qt.UserRole + 3   # a group's default fold state (until the user opens/folds it)
TARGET_ROLE = Qt.UserRole + 4  # a group row: the AniList entry its buttons act on (the season you're on)
FILTERS = [("LOCAL", "On this PC"), ("TRAKT", "TV && Movies"), ("CURRENT", "Watching"), ("PLANNING", "Planned"), ("COMPLETED", "Completed"), ("PAUSED", "Paused"),
           ("DROPPED", "Dropped"), ("ALL", "All")]
# column titles per view (same 5 columns, different meaning)
HEADERS = {"anilist": ["Title", "Progress", "Status", "Downloaded", "Next"],
           "local": ["Title", "Watched", "Player · linked to", "Size", "Next"],
           "trakt": ["Title", "Episodes", "Status", "Last watched", "Next up"]}
# toolbar buttons: key, text, icon ("" = text only), tooltip
ACTIONS = [
    ("next", "Watch next", "globe", "Open the next episode on aniplus (or play it if downloaded)"),
    ("play", "Play downloaded", "play", "Play the next downloaded episode in the built-in player"),
    ("minus", "−1", "", "One episode less"),
    ("plus", "+1", "", "One more episode watched"),
    ("set", "Set progress…", "edit", "Type the last episode you watched, or change the status"),
    ("lplay", "Play", "play", "Play the selected video in the built-in player (continues where you stopped). "
                              "For a show: its next unwatched episode."),
    ("lstart", "Play from start", "prev", "Play the selected video from the beginning"),
    ("lwatched", "Mark watched", "check", "Mark as watched (also on AniList / Trakt when the show is linked)"),
    ("lunwatched", "Mark unwatched", "clear", "Forget that this video was watched"),
    ("lfolder", "Open folder", "folder", "Show the file in Explorer"),
    ("lmatch", "Link show…", "link", "Link this show to AniList (anime) or Trakt (TV) once, so what you watch "
                                    "here is marked there too"),
    ("topen", "Open on Trakt", "globe", "Open the show on trakt.tv"),
    ("nsync", "Netflix sync now", "sync", "Read every Netflix profile's viewing history now (Chrome, a minimized "
                                         "window, about a minute). It also happens by itself every night."),
    ("dups", "Find duplicates…", "search", "Episodes / movies saved more than once on this PC (4K copies don't "
                                           "count) - the extra copies can go to the Recycle Bin"),
    ("clean", "Clean space…", "delete", "Delete episodes and movies you watched, with their 4K copies"),
    ("add", "Add show…", "add", "Search AniList and add a show to your list"),
    ("page", "Show page", "info", "Banner, seasons & movies, episodes, cast and 4K wallpapers (Ctrl+I)"),
]
VIEW_ACTIONS = {"anilist": {"next", "play", "minus", "plus", "set", "clean", "add", "page"},
                "local": {"lplay", "lstart", "lwatched", "lunwatched", "lfolder", "lmatch", "dups", "clean"},
                "trakt": {"lplay", "lstart", "lwatched", "lunwatched", "lfolder", "lmatch", "topen", "nsync", "dups", "clean"}}
BIG_GROUP = 4  # AniList groups with more rows than this start folded (except in Watching)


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
        # signed in: one thin line instead of the two cards (sign in / out lives in Settings -> Accounts)
        self.acc_line = QWidget()
        al = QHBoxLayout(self.acc_line)
        al.setContentsMargins(4, 0, 0, 0)
        al.setSpacing(6)
        self.acc_text = QLabel()
        self.acc_text.setObjectName("muted")
        al.addWidget(self.acc_text, 1)
        self.nf_review_btn = QPushButton()
        self.nf_review_btn.setObjectName("chip")
        self.nf_review_btn.setCursor(Qt.PointingHandCursor)
        self.nf_review_btn.setToolTip("Netflix watches waiting for your OK before they go to AniList / Trakt")
        self.nf_review_btn.clicked.connect(lambda: self.w.netflix_review())
        al.addWidget(self.nf_review_btn)
        for text, tip, fn in (("Sync now", "AniList and Trakt", self._sync_all),
                              ("Accounts…", "Sign in / out, Netflix, Chrome", lambda: self.w.open_settings("Accounts")),
                              ("✕", "Hide this line (Settings → Accounts brings it back)", self._hide_acc_line)):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.setObjectName("chip")
            b.clicked.connect(lambda _=False, f=fn: f())
            al.addWidget(b)
        v.addWidget(self.acc_line)

        # "match these shows" banner
        self.unmatched_box = QFrame()
        self.unmatched_box.setObjectName("card")
        self.unmatched_layout = QHBoxLayout(self.unmatched_box)
        self.unmatched_layout.setContentsMargins(12, 6, 12, 6)
        self.unmatched_layout.setSpacing(8)
        v.addWidget(self.unmatched_box)

        # filters + row actions (wrap to a second line in a narrow window)
        from flow_layout import FlowLayout
        bar_w = QWidget()
        bar = FlowLayout(bar_w, spacing=6)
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
        self.search = QLineEdit()   # (in the toolbar row below: it has room in every view and window size)
        self.search.setPlaceholderText("Filter…")
        self.search.setFixedWidth(170)
        self.search.textChanged.connect(lambda _: self.refresh())
        v.addWidget(bar_w)

        # folder bar (only in "On this PC")
        self.folder_bar = QWidget()
        fb = QHBoxLayout(self.folder_bar)
        fb.setContentsMargins(0, 0, 0, 0)
        self.folder_label = QLabel()
        self.folder_label.setWordWrap(True)
        fb.addWidget(self.folder_label, 1)
        self.folder_btns = []
        for label, fn in (("Add folder…", self.add_folder), ("Remove folder…", self.remove_folder),
                          ("Rescan", lambda: self.w.lib.rescan())):
            b = QPushButton(label)
            self.folder_btns.append((b, label))
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(fn)
            fb.addWidget(b)
        v.addWidget(self.folder_bar)
        self.folder_bar.hide()

        actions_w = QWidget()
        actions = FlowLayout(actions_w, spacing=2)
        self.action_buttons = {}
        for key, label, ic, tip in ACTIONS:
            b = QToolButton()
            b.setObjectName("action")
            b.setText(label)
            b.setToolTip(tip)
            # −1 / +1 are clear as text alone (an extra minus/plus icon showed the sign twice)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if ic else Qt.ToolButtonTextOnly)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.do(k))
            b.icon_name = ic
            actions.addWidget(b)
            self.action_buttons[key] = b
        actions.addStretch()
        actions.addWidget(self.search)
        self.fold_buttons = {}
        for key, label, ic, tip in (("expand", "Expand all", "down", "Open every group"),
                                    ("collapse", "Collapse all", "up", "Fold every group to one line")):
            b = QToolButton()
            b.setObjectName("action")
            b.setText(label)
            b.setToolTip(tip)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.fold_all(k == "expand"))
            b.icon_name = ic
            actions.addWidget(b)
            self.fold_buttons[key] = b
        v.addWidget(actions_w)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(HEADERS["anilist"])
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(16)
        self.tree.setUniformRowHeights(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setSortingEnabled(False)
        self.tree.setExpandsOnDoubleClick(False)  # handled in _activated (also for Enter)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)  # the title takes the room the others leave
        hdr.setMinimumSectionSize(60)
        hdr.sectionResized.connect(self._column_resized)
        hdr.setContextMenuPolicy(Qt.CustomContextMenu)
        hdr.customContextMenuRequested.connect(self._header_menu)
        self._sizing = False      # True while the page sets widths itself (not a user drag)
        self._filling = False     # True while the tree is rebuilt (folds then aren't user choices)
        self._view = None
        self.tree.itemActivated.connect(self._activated)  # double-click or Enter
        self.tree.itemCollapsed.connect(lambda it: self._folded(it, False))
        self.tree.itemExpanded.connect(lambda it: self._folded(it, True))
        self._save_later = QTimer(self)
        self._save_later.setSingleShot(True)
        self._save_later.timeout.connect(lambda: self.w.lib.save())
        self.tree.itemSelectionChanged.connect(self._update_actions)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        from PySide6.QtGui import QKeySequence, QShortcut
        QShortcut(QKeySequence.Delete, self.tree, self.remove_selected, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence("Ctrl+I"), self.tree, lambda: self.do("page"), context=Qt.WidgetShortcut)
        self.show_windows = []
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
        for b in list(self.action_buttons.values()) + list(self.fold_buttons.values()):
            if b.icon_name:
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
        from shiboken6 import isValid
        for win in [x for x in getattr(self, "show_windows", []) if isValid(x)]:
            win.refresh()
        self._refresh()

    def _refresh(self):
        """One group per franchise (from AniList's relation graph): seasons, movies and OVAs in watch
        order, plus smart rows for seasons that aren't on the list."""
        self._update_account()
        self._update_unmatched()
        text = self.search.text().strip().lower()
        view = {"LOCAL": "local", "TRAKT": "trakt"}.get(self.filter, "anilist")
        keep = self._row_key(self.tree.selectedItems()[0]) if self.tree.selectedItems() else None
        scroll = self.tree.verticalScrollBar().value()
        self._filling = True
        try:
            self.tree.clear()
            self._set_view(view)
            self.folder_bar.setVisible(view == "local")
            if view == "trakt":
                self._fill_trakt(text)
            elif view == "local":
                self._fill_local(text)
            else:
                self._fill_anilist(text)
            self._finish_rows(text, keep)
        finally:
            self._filling = False
        self._fit_columns()
        self.tree.verticalScrollBar().setValue(scroll)
        self._update_actions()

    # ------------------------------------------------------------------ folds, columns, selection
    def _row_key(self, row):
        if row is None:
            return None
        if row.data(0, MID_ROLE):
            return ("m", row.data(0, MID_ROLE))
        if row.data(0, GROUP_ROLE):
            return ("g", row.data(0, GROUP_ROLE))
        a = row.data(0, ACTION_ROLE)
        return ("a", a[0], a[1]) if a and a[0] in ("play", "trakt") else None

    def _all_rows(self):
        """Every row, groups first, at any depth (franchise > split season > part)."""
        def walk(row):
            yield row
            for j in range(row.childCount()):
                yield from walk(row.child(j))
        for i in range(self.tree.topLevelItemCount()):
            yield from walk(self.tree.topLevelItem(i))

    @staticmethod
    def _rows_under(row):
        for j in range(row.childCount()):
            yield row.child(j)
            yield from LibraryPage._rows_under(row.child(j))

    def _finish_rows(self, text: str, keep):
        """Folds (the user's choice, remembered in library.json, else the group's default), full-text
        tooltips for every cell, and the selection from before the refresh."""
        folds = self.w.lib.ui.get("fold", {})
        for row in list(self._all_rows()):
            key = row.data(0, GROUP_ROLE)
            if row.childCount():
                state = folds.get(key) if key else None
                row.setExpanded(bool(text) or (state if state is not None else bool(row.data(0, OPEN_ROLE))))
        selected = None
        for row in self._all_rows():
            for col in range(5):
                if row.text(col) and not row.toolTip(col):
                    row.setToolTip(col, row.text(col))
            if keep and selected is None and self._row_key(row) == keep:
                selected = row
        while selected and selected.parent() and not selected.parent().isExpanded():
            selected = selected.parent()  # selecting inside a folded group would open it again
        if selected:
            selected.setSelected(True)
            self.tree.setCurrentItem(selected)

    def _folded(self, row, expanded: bool):
        if self._filling:
            return
        key = row.data(0, GROUP_ROLE)
        if key:
            self.w.lib.ui.setdefault("fold", {})[key] = expanded
            self._save_later.start(800)

    def fold_all(self, expand: bool):
        for row in list(self._all_rows()):
            if row.childCount():
                row.setExpanded(expand)  # each change is remembered (_folded)

    def _set_view(self, view: str):
        if view == self._view:
            return
        self._view = view
        self.tree.setHeaderLabels(HEADERS[view])
        self._apply_saved_columns()

    def _apply_saved_columns(self):
        saved = self.w.lib.ui.get("columns", {}).get(self._view)
        if saved:
            self._sizing = True
            for i, wdt in enumerate(saved[:4], start=1):
                self.tree.setColumnWidth(i, max(60, int(wdt)))
            self._sizing = False

    def _fit_columns(self):
        """Columns the user hasn't sized fit their text (header included), within reason; the title
        column gets the rest. Cut-off text still shows in full as a tooltip."""
        if self.w.lib.ui.get("columns", {}).get(self._view):
            return
        self._sizing = True
        fm = self.tree.header().fontMetrics()
        for i in range(1, 5):
            self.tree.resizeColumnToContents(i)
            head = fm.horizontalAdvance(self.tree.headerItem().text(i)) + 28
            self.tree.setColumnWidth(i, min(300, max(80, head, self.tree.columnWidth(i) + 12)))
        # a small window: the title keeps at least 40 % of the width, the other columns shrink alike
        avail = self.tree.viewport().width()
        rest = sum(self.tree.columnWidth(i) for i in range(1, 5))
        if avail > 200 and rest > avail * 0.6:
            k = avail * 0.6 / rest
            for i in range(1, 5):
                self.tree.setColumnWidth(i, max(60, int(self.tree.columnWidth(i) * k)))
        self._sizing = False

    def _column_resized(self, index: int, _old: int, _new: int):
        if self._sizing or self._filling or index == 0 or not self._view:
            return
        self.w.lib.ui.setdefault("columns", {})[self._view] = [self.tree.columnWidth(i) for i in range(1, 5)]
        self._save_later.start(800)

    def _header_menu(self, pos):
        menu = QMenu(self)
        menu.addAction("Fit columns to their text", self.reset_columns)
        menu.exec(self.tree.header().mapToGlobal(pos))

    def reset_columns(self):
        self.w.lib.ui.get("columns", {}).pop(self._view, None)
        self._fit_columns()
        self._save_later.start(800)

    # ------------------------------------------------------------------ AniList view
    def _fill_anilist(self, text: str):
        lib = self.w.lib
        c = self.w.colors
        downloaded = lib.downloaded(self.w.m.items)
        selected = None
        groups = []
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
            parent.setData(0, GROUP_ROLE, f"al|{g['id']}")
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
            # a season split into parts: one "Season 2" row with "Part 1", "Part 2" below it
            parts: dict[int, list] = {}
            for it, e in match:
                if it.get("part"):
                    parts.setdefault(it["season"], []).append((it, e))
            done_seasons = set()
            for it, e in match:
                sn = it.get("season")
                if sn in parts and len(parts[sn]) > 1:
                    if sn in done_seasons:
                        continue
                    done_seasons.add(sn)
                    parent.addChild(self._season_row(g, sn, parts[sn], downloaded))
                else:
                    parent.addChild(self._entry_row(it, e, downloaded.get(it["id"], {}), selected))
            target = self._target(match)
            parent.setData(0, TARGET_ROLE, target)
            # folded, the group line shows the season you're on: progress, status, next episode
            trow = next((r for r in self._rows_under(parent) if r.data(0, MID_ROLE) == target), None)
            if trow is not None:
                label = next((it["label"] for it, _ in match if it["id"] == target), "")
                short = "" if label == "TV series" or len(g["items"]) == 1 else label.replace("Season ", "S") + ": "
                parent.setText(1, short + trow.text(1))
                parent.setText(2, trow.text(2))
                parent.setToolTip(1, f"{len(g['items'])} on your list · {label}")
                if not (g["new_season"] or trow.text(4).startswith("Finished") and g["next_missing"]):
                    parent.setText(4, trow.text(4))
                    parent.setForeground(4, trow.foreground(4))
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
            if self.filter in ("ALL", "PLANNING", "COMPLETED") and g.get("movies"):
                for m in g["movies"][:4]:
                    name = m["title"].get("english") or m["title"].get("romaji") or ""
                    row = QTreeWidgetItem([f"{m['label']}  ·  {name}", "", "Not on your list", "", "Add to list"])
                    row.setData(0, ACTION_ROLE, ("add", m["id"]))
                    row.setToolTip(0, "A movie of this show - double-click to add it to your list (Planned)")
                    row.setForeground(0, QColor(c["muted"]))
                    row.setForeground(2, QColor(c["muted"]))
                    row.setForeground(4, QColor(c["accent"]))
                    parent.addChild(row)
            # small groups start open; big ones (many seasons/movies) start folded, except in Watching
            parent.setData(0, OPEN_ROLE, self.filter == "CURRENT" or parent.childCount() <= BIG_GROUP)
        if not lib.signed_in and not lib.entries:
            self.empty.setText("Sign in with AniList to see your list here - the same list as on your phone.")
        elif not groups:
            self.empty.setText(f"Nothing matches '{text}' here." if text else
                               "Nothing here." if lib.entries else "Your AniList list is empty.")
        self.empty.setVisible(not groups)

    def _status_ok(self, st) -> bool:
        return self.filter == "ALL" or st == self.filter or (self.filter == "CURRENT" and st == "REPEATING")

    def _target(self, match) -> int | None:
        """The entry a group row acts on (Watch next / +1 on the group): the first season on the list
        that isn't finished, else the last one (Watch next then moves on to the next season)."""
        line = [(it, e) for it, e in match if it.get("season")] or list(match)
        for it, e in line:
            total = (e.get("media") or {}).get("episodes")
            if e.get("status") != "COMPLETED" and not (total and (e.get("progress") or 0) >= total):
                return it["id"]
        return line[-1][0]["id"] if line else None

    def _season_row(self, g: dict, season: int, parts: list, downloaded: dict) -> QTreeWidgetItem:
        """A "Season 2" row with its parts (separate AniList entries) as rows below it."""
        prog = sum((e.get("progress") or 0) for _, e in parts)
        totals = [(e.get("media") or {}).get("episodes") for _, e in parts]
        total = sum(totals) if all(totals) else None
        statuses = {e.get("status") for _, e in parts}
        row = QTreeWidgetItem([f"Season {season}", f"{prog} / {total or '?'}",
                               STATUS_LABEL.get(statuses.pop(), "") if len(statuses) == 1 else "", "", ""])
        row.setFont(0, _bold(row.font(0)))
        row.setData(0, GROUP_ROLE, f"al|{g['id']}|s{season}")
        row.setData(0, OPEN_ROLE, True)
        target = self._target(parts)
        row.setData(0, TARGET_ROLE, target)
        for it, e in parts:
            child = self._entry_row(it, e, downloaded.get(it["id"], {}), None,
                                    it["label"].split(" · ", 1)[-1])  # "Part 1", "Part 1 & 2"
            row.addChild(child)
            if it["id"] == target:
                row.setText(4, child.text(4))
        return row

    def _entry_row(self, it: dict, e: dict, dl: dict, selected, label: str = "") -> QTreeWidgetItem:
        c = self.w.colors
        lib = self.w.lib
        mid = it["id"]
        m = e.get("media") or {}
        total = m.get("episodes")
        prog = e.get("progress") or 0
        nxt = prog + 1
        finished = bool(total and prog >= total)
        later = "" if finished else lib.not_out(mid, nxt)
        na = lib.media_for(mid).get("nextAiringEpisode") or {}
        if finished:
            ns = lib.next_season(mid)
            nxt_text = "Finished" + (f" → {ns['label']}" if ns and (lib.entries.get(ns["id"]) or {}).get(
                "status") != "COMPLETED" else "")
        elif later and na.get("airingAt") and m.get("status") != "NOT_YET_RELEASED":
            nxt_text = f"Ep {nxt} airs " + _when(na["airingAt"] + (nxt - na.get("episode", nxt)) * 604800)
        elif later:
            nxt_text = "Not out yet"
        else:
            nxt_text = f"Ep {nxt}" + ("  ·  downloaded" if nxt in dl else "")
        dl_text = f"{len(dl)} ep" + ("s" if len(dl) != 1 else "") if dl else ""
        title = title_of(m)
        row = QTreeWidgetItem([f"{label or it['label']}  ·  {title}", f"{prog} / {total or '?'}",
                               STATUS_LABEL.get(e.get("status"), "-"), dl_text, nxt_text])
        row.setData(0, MID_ROLE, mid)
        row.setToolTip(0, title)
        if str(mid) in lib.pending:
            row.setForeground(1, QColor(c["warn"]))
            row.setToolTip(1, "Not saved to AniList yet - will retry")
        if later:
            row.setForeground(4, QColor(c["muted"]))
            row.setToolTip(4, later)
        elif nxt in dl:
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
        compact = lib.signed_in
        self.account.setVisible(not compact)
        self.trakt_card.setVisible(False)    # Trakt: Settings -> Accounts (and the thin line)
        show_line = compact and self.w.m.settings.get("library_accounts_line", True) is not False
        self.acc_line.setVisible(show_line)
        if show_line:
            sep = " &nbsp;·&nbsp; "
            al_state = {"syncing": "syncing…", "error": f"<span style='color:{c['danger']}'>{lib.error}</span>"}.get(
                lib.state, f"synced {_ago(lib.last_sync)}" if lib.last_sync else "not synced yet")
            parts = [f"<b>AniList</b> {lib.user['name']} {al_state}"]
            if lib.trakt_client_id:
                if lib.trakt_signed_in:
                    tr = {"syncing": "syncing…", "error": f"<span style='color:{c['danger']}'>{lib.trakt_error}</span>"}\
                        .get(lib.trakt_state, "connected")
                    parts.append(f"<b>Trakt</b> {lib.trakt_user.get('name')} {tr}")
                else:
                    parts.append("<b>Trakt</b> not connected")
            nf = getattr(self.w, "netflix", None)
            if nf is not None and (nf.profiles or nf.busy or nf.last_error):
                import time as _t
                state = "syncing…" if nf.busy else (
                    f"<span style='color:{c['danger']}'>{nf.last_error[:60]}</span>" if nf.last_error else
                    "synced " + _t.strftime("%d.%m %H:%M", _t.localtime(nf.last_run)))
                parts.append(f"<b>Netflix</b> {len(nf.profiles)} profiles {state}")
            self.acc_text.setText(sep.join(parts))
        n_rev = len(getattr(lib, "netflix_review", []) or [])
        self.nf_review_btn.setText(f"Review Netflix ({n_rev})…")
        self.nf_review_btn.setVisible(bool(n_rev) and show_line)
        need_id = not lib.signed_in and not lib.client_id
        self.client_id.setVisible(need_id)
        self.sign_in_btn.setVisible(not lib.signed_in)
        self.sync_btn.setVisible(lib.signed_in)
        self.sync_btn.setEnabled(lib.state != "syncing")
        self.sign_out_btn.setVisible(lib.signed_in)
        if lib.trakt_client_id:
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
        where = "AniList or Trakt" if self.w.lib.trakt_signed_in else "AniList"
        title = QLabel("<b>Link once:</b>")
        title.setToolTip(f"Link these to {where} once - after that, what you watch is marked automatically")
        lay.addWidget(title)
        for key, u in items[:4]:   # one line: a button per show / movie
            what = "movie" if u.get("kind") == "movie" else f"S{u['season'] or 1}"
            b = QPushButton(f"{u['series']} · {what}  Link…")
            b.setObjectName("chip")
            b.setCursor(Qt.PointingHandCursor)
            eps = ", ".join(str(x) for x in sorted(u.get("episodes") or []))
            if eps:
                b.setToolTip(f"Watched episode(s) {eps}")
            b.clicked.connect(lambda _=False, uu=u: self.match_dialog(uu["series"], uu["season"], uu.get("kind", "episode")))
            lay.addWidget(b)
        if len(items) > 4:
            lay.addWidget(QLabel(f"+{len(items) - 4} more"))
        lay.addStretch(1)

    def _activated(self, row, _col=0):
        """Double-click or Enter on a row."""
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
        elif action and action[0] == "trakt_movie":
            webbrowser.open(f"https://trakt.tv/movies/{action[1]}")
        elif action and action[0] == "netflix" and action[1]:
            webbrowser.open(f"https://www.netflix.com/title/{action[1]}")
        elif action and action[0] == "add":
            m = lib.media_for(action[1])
            lib.set_progress(action[1], 0, "PLANNING", m)
            self.w.status(f"Added {title_of(m)} to your list (Planned)")
        elif row.data(0, MID_ROLE):
            self.do("next")
        elif row.childCount():
            row.setExpanded(not row.isExpanded())

    _double_click = _activated  # older name

    def current_id(self) -> int | None:
        """The selected AniList entry; on a franchise/season row, the season you're on."""
        rows = self.tree.selectedItems()
        if not rows or self.filter in ("LOCAL", "TRAKT"):
            return None
        return rows[0].data(0, MID_ROLE) or rows[0].data(0, TARGET_ROLE)

    def current_local(self) -> dict | None:
        """The selected row in "On this PC": {"file": file dict} for a video, {"show": name, "files": [...]}
        for a show group (its episodes in order)."""
        rows = self.tree.selectedItems()
        if not rows or self.filter not in ("LOCAL", "TRAKT"):
            return None
        row = rows[0]
        a = row.data(0, ACTION_ROLE)
        by_path = {f["path"]: f for f in self.w.lib.local_files}
        if a and a[0] == "play" and a[1] in by_path:
            return {"file": by_path[a[1]]}
        key = row.data(0, GROUP_ROLE) or ""
        if key.startswith("local|show|"):
            name = key[len("local|show|"):]
            files = sorted((f for f in self.w.lib.local_files if f["series"] == name),
                           key=lambda f: (f["season"], f["episode"]))
            return {"show": name, "files": files} if files else None
        return None

    def _local_target(self) -> dict | None:
        """The video Play acts on: the selected one, or a show's next unwatched (or started) episode."""
        sel = self.current_local()
        if not sel:
            return None
        if "file" in sel:
            return sel["file"]
        prog = self.w.lib.progress_of
        return next((f for f in sel["files"] if not prog(f["path"]).get("watched")), sel["files"][0])

    def _update_actions(self):
        view = self._view or "anilist"
        for k, b in self.action_buttons.items():
            b.setVisible(k in VIEW_ACTIONS[view])
        has = self.current_id() is not None
        for k in ("next", "play", "minus", "plus", "set", "page"):
            self.action_buttons[k].setEnabled(has)
        self.action_buttons["add"].setEnabled(True)
        if has:
            mid = self.current_id()
            dl = self.w.lib.downloaded(self.w.m.items).get(mid, {})
            self.action_buttons["play"].setEnabled(bool(dl))
        sel = self.current_local()
        target = self._local_target()
        for k in ("lplay", "lstart", "lfolder", "lmatch"):
            self.action_buttons[k].setEnabled(bool(sel))
        pr = self.w.lib.progress_of(target["path"]) if target else {}
        resume = target and (pr.get("pos") or 0) > 60 and not pr.get("watched")
        self.action_buttons["lplay"].setText(
            ("Resume" if resume else "Play") + (f" S{target['season']:02d}E{target['episode']:02d}"
                                               if sel and "show" in sel and target.get("episode") else ""))
        watched = bool(sel and "file" in sel and pr.get("watched"))
        self.action_buttons["lwatched"].setEnabled(bool(sel and "file" in sel and not watched))
        self.action_buttons["lunwatched"].setEnabled(watched)
        self.action_buttons["lmatch"].setEnabled(bool(sel and (self._local_series(sel) or
                                                         ("file" in sel and not sel["file"].get("series")))))
        rows = self.tree.selectedItems()
        a = rows[0].data(0, ACTION_ROLE) if rows else None
        self.action_buttons["topen"].setEnabled(bool(a and a[0] in ("trakt", "trakt_movie")))

    def set_filter(self, key: str):
        self.filter = key
        self.filter_buttons[key].setChecked(True)
        self.refresh()

    def select_media(self, media_id: int):
        for row in self._all_rows():
            if row.data(0, MID_ROLE) == media_id:
                up = row.parent()
                while up:
                    up.setExpanded(True)
                    up = up.parent()
                self.tree.clearSelection()
                row.setSelected(True)
                self.tree.setCurrentItem(row)
                self.tree.scrollToItem(row)
                return True
        return False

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
                self.add_to_list(d.chosen)
            return
        if key == "page":
            if self.current_id() is not None:
                self.open_show(self.current_id())
            return
        if key.startswith("l"):
            self.do_local(key)
            return
        if key == "nsync":
            self.w.netflix_sync_now()
            return
        if key == "clean":
            import clean_dialog
            clean_dialog.open_clean(self.w)
            return
        if key == "dups":
            import dup_dialog
            dup_dialog.open_duplicates(self.w)
            return
        if key == "topen":
            rows = self.tree.selectedItems()
            a = rows[0].data(0, ACTION_ROLE) if rows else None
            if a and a[0] in ("trakt", "trakt_movie"):
                webbrowser.open(f"https://trakt.tv/{'shows' if a[0] == 'trakt' else 'movies'}/{a[1]}")
            return
        mid = self.current_id()
        if mid is None:
            return
        e = lib.entries.get(mid) or {}
        prog = e.get("progress") or 0
        if key in ("plus", "set"):
            if key == "plus":
                lib.set_progress(mid, prog + 1)
            else:
                d = ProgressDialog(self, e)
                if not d.exec():
                    return
                lib.set_progress(mid, d.value(), d.status())
            if (lib.entries.get(mid) or {}).get("status") == "COMPLETED" and e.get("status") != "COMPLETED":
                self.w.status(f"Finished {title_of(lib.media_for(mid))}." + lib._advance(mid))
        elif key == "minus":
            lib.set_progress(mid, prog - 1)
        elif key in ("next", "play"):
            if key == "next":
                target, ep = lib.next_step(mid)
                if ep is None:
                    self.w.status(f"You've watched all of {title_of(lib.media_for(mid))} - no later season "
                                  "on AniList yet.")
                    return
                why = lib.not_out(target, ep)
                if why:  # nothing to open yet: say so instead of opening aniplus
                    self.w.status(why)
                    return
                if target != mid:
                    t = lib.entries.get(target)
                    if not t or t.get("status") in (None, "PLANNING", "PAUSED"):
                        lib.set_progress(target, (t or {}).get("progress") or 0, "CURRENT", lib.media_for(target))
                    self.w.status(f"Moving on to {lib.season_label(target)}…")
                    mid, prog = target, ep - 1
                    self.select_media(mid)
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

    def add_to_list(self, media: dict):
        """Add a show (Planned) and show it: the Planned view, the new row selected."""
        lib = self.w.lib
        on_list = media["id"] in lib.entries
        if not on_list:
            lib.set_progress(media["id"], 0, "PLANNING", media)
        e = lib.entries.get(media["id"]) or {}
        status = e.get("status") or "PLANNING"
        self.set_filter(status if status in dict(FILTERS) else "ALL")
        if not self.select_media(media["id"]):
            self.set_filter("ALL")
            self.select_media(media["id"])
        where = STATUS_LABEL.get(status, status)
        self.w.status((f"{title_of(media)} is already on your list ({where})" if on_list else
                       f"Added {title_of(media)} to your list ({where})") + " - Watch next opens its next episode.")
        self._suggest_for = (media["id"], time.time())
        QTimer.singleShot(0, self._maybe_suggest)

    def _maybe_suggest(self):
        """After Add show: once the show's relations are read, offer its other seasons and movies."""
        pending = getattr(self, "_suggest_for", None)
        if not pending:
            return
        mid, since = pending
        if time.time() - since > 60:
            self._suggest_for = None
            return
        others = self.w.lib.also_in_franchise(mid)
        if others is None:
            QTimer.singleShot(1000, self._maybe_suggest)   # still reading AniList
            return
        self._suggest_for = None
        if not others:
            return
        d = AlsoAddDialog(self, title_of(self.w.lib.media_for(mid)), others)
        if d.exec():
            for m in d.chosen():
                self.w.lib.set_progress(m["id"], 0, "PLANNING", self.w.lib.media_for(m["id"]))
            if d.chosen():
                self.w.status(f"Added {len(d.chosen())} more to your list (Planned)")

    def _local_series(self, sel: dict):
        """(series, season) of the selected local video/show, or None for a movie."""
        f = sel.get("file") or (sel.get("files") or [None])[0]
        return (f["series"], f["season"]) if f and f.get("series") else None

    def do_local(self, key: str):
        lib = self.w.lib
        sel = self.current_local()
        if not sel:
            self.w.status("Select a video (or a show) first.")
            return
        f = self._local_target()
        if key == "lplay":
            self._play_local(f["path"], f["series"], f["season"], f["episode"], f["title"])
        elif key == "lstart":
            lib.resume.pop(f["path"], None)
            p = lib.local_progress.get(f["path"])
            if p:
                p["pos"] = 0
            self._play_local(f["path"], f["series"], f["season"], f["episode"], f["title"])
        elif key == "lwatched":
            msg = lib.local_mark(f["path"], True)
            self.w.status(msg or f"Marked {f['title']} as watched")
        elif key == "lunwatched":
            msg = lib.local_mark(f["path"], False)
            self.w.status(f"{f['title']} is unwatched again" + (f" - {msg}" if msg else ""))
        elif key == "lfolder":
            import subprocess
            subprocess.Popen(["explorer", "/select,", os.path.normpath(f["path"])])
        elif key == "lmatch":
            ser = self._local_series(sel)
            if ser:
                self.match_dialog(ser[0], ser[1])
            elif "file" in sel and not sel["file"].get("series"):   # a movie: link it to a Trakt movie
                self.match_dialog(sel["file"]["title"], None, "movie")
        self.refresh()

    def _menu(self, pos):
        row = self.tree.itemAt(pos)
        if row is not None and not row.isSelected():
            self.tree.clearSelection()
            row.setSelected(True)
        menu = QMenu(self)
        view = self._view or "anilist"
        keys = [k for k, *_ in ACTIONS if k in VIEW_ACTIONS[view] and k != "add"]
        for key in keys:
            b = self.action_buttons[key]
            if b.isEnabled():
                menu.addAction(b.icon(), b.text(), lambda k=key: self.do(k))
        mid = self.current_id()
        if view == "anilist" and mid is not None:
            m = (self.w.lib.entries.get(mid) or {}).get("media") or {}
            menu.addSeparator()
            menu.addAction("Open on AniList", lambda: webbrowser.open(f"https://anilist.co/anime/{mid}"))
            if m:
                menu.addAction("Search on aniplus", lambda: webbrowser.open(self.w.lib.episode_url(mid, 10 ** 6)))
            if mid in self.w.lib.entries:
                auto = menu.addAction("Auto-download new episodes")
                auto.setCheckable(True)
                auto.setChecked(mid in self.w.lib.auto_shows)
                auto.toggled.connect(lambda on, m=mid: self.w.auto.turn_on(self, m) if on
                                     else self.w.lib.set_auto(m, False))
                menu.addSeparator()
                menu.addAction(theme.icon("clear", self.w.colors["text"], 16), "Remove from list…\tDel",
                               self.remove_selected)
        if view != "anilist" and self.filter == "LOCAL":
            sel = self.current_local()
            if sel:
                import upscale_menu
                files = [sel["file"]] if "file" in sel else sel["files"]
                f0 = files[0]
                mid, ep = (self.w.lib.file_episode(f0["path"]) or (None, None)) if len(files) == 1 else (None, None)
                upscale_menu.add_actions(menu, self, [f["path"] for f in files], self.w, mid, ep)
        if menu.isEmpty():
            return
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def open_show(self, media_id: int):
        """The show page (banner, seasons, episodes, wallpapers) in its own window."""
        from shiboken6 import isValid
        from show_page import ShowWindow
        win = ShowWindow(self.w, media_id)
        self.show_windows = [x for x in self.show_windows if isValid(x)] + [win]
        win.show()
        return win

    def remove_selected(self):
        """Take the selected show off the AniList list (e.g. added by mistake), after asking."""
        if (self._view or "anilist") != "anilist":
            return
        mid = self.current_id()
        if mid is None or mid not in self.w.lib.entries:
            return
        name = title_of(self.w.lib.media_for(mid))
        if QMessageBox.question(self, "Remove from list",
                                f"Remove {name} from your list?\nIt is also removed on AniList "
                                "(your progress for it is lost).") != QMessageBox.Yes:
            return
        self.w.lib.remove(mid)
        self.w.status(f"Removed {name} from your list")

    def match_dialog(self, series: str, season, kind: str = "episode"):
        d = MatchDialog(self, self.w.lib, series, season, movie=(kind == "movie"))
        if d.exec() and d.chosen:
            if d.chosen.get("_trakt"):
                self.w.lib.match_trakt(series, season, d.chosen)
                self.w.status(f"Linked '{series}' to {d.chosen['title']} on Trakt")
            else:
                self.w.lib.match(series, season, d.chosen)
                self.w.status(f"Linked '{series}' season {season} to {title_of(d.chosen)} on AniList")
            sent = self.w.lib.send_local_watched(series, season)
            if sent:
                self.w.status(f"Linked '{series}' - {sent} episode(s) already watched on this PC were sent too")

    def fit(self, narrow: bool, short: bool):
        """A small window (main window's _fit_layout): toolbar icons only (tooltips name them), one-line folder
        bar, shorter buttons - the list keeps the room."""
        self._compact = narrow or short
        for b in list(self.action_buttons.values()) + list(self.fold_buttons.values()):
            if getattr(b, "icon_name", ""):
                b.setToolButtonStyle(Qt.ToolButtonIconOnly if self._compact else Qt.ToolButtonTextBesideIcon)
                if b.text() and b.text() not in b.toolTip():
                    b.setToolTip(f"{b.text()} - {b.toolTip()}")
        for b, label in self.folder_btns:
            b.setText({"Add folder…": "Add…", "Remove folder…": "Remove…"}.get(label, label) if self._compact
                      else label)
        self.search.setFixedWidth(120 if narrow else 170)
        if self.isVisible():
            self.refresh()

    def _sync_all(self):
        lib = self.w.lib
        lib.sync()
        if lib.trakt_signed_in:
            lib.trakt_refresh()
        self._update_account()

    def _hide_acc_line(self):
        self.w.m.settings["library_accounts_line"] = False
        self.w.m.save_settings()
        self.w.status("Accounts line hidden - Settings → Accounts brings it back")
        self._update_account()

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
        lib = self.w.lib
        c = self.w.colors
        folders = lib.local_folders
        compact = getattr(self, "_compact", False)
        self.folder_label.setWordWrap(not compact)
        self.folder_label.setToolTip("  ·  ".join(folders))
        self.folder_label.setText("Folders: " + ("  ·  ".join(folders) if folders else
                                                   "none yet - add the folders where your TV shows and movies are.")
                                  + ("<br><span style='color:%s'>Double-click a video (or select it and press Play) "
                                     "to watch it in the built-in player.</span>" % c["muted"]
                                     if folders and not compact else ""))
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
            row.setToolTip(0, f"{f['path']}\nDouble-click to play")
            if pr.get("watched"):
                row.setForeground(1, QColor(c["success"]))
            elif row.text(4):
                row.setForeground(4, QColor(c["accent"]))
            return row

        by_path = {f["path"]: f for f in files}
        cont = [by_path[pth] for pth in lib.continue_watching() if pth in by_path]
        if cont:
            g = QTreeWidgetItem(["Continue watching", "", "", "", ""])
            g.setFont(0, _bold(g.font(0)))
            g.setData(0, GROUP_ROLE, "local|continue")
            g.setData(0, OPEN_ROLE, True)
            for f in cont[:10]:
                g.addChild(file_row(f, f["title"]))
            self.tree.addTopLevelItem(g)
        shows: dict[str, list] = {}
        movies = []
        for f in files:
            (shows.setdefault(f["series"], []) if f["series"] else movies).append(f)
        for name in sorted(shows, key=str.lower):
            eps = sorted(shows[name], key=lambda f: (f["season"], f["episode"]))
            g = QTreeWidgetItem([name, f"{sum(1 for f in eps if lib.progress_of(f['path']).get('watched'))} / "
                                       f"{len(eps)} watched", "", "", ""])
            g.setFont(0, _bold(g.font(0)))
            g.setData(0, GROUP_ROLE, "local|show|" + name)
            g.setData(0, OPEN_ROLE, False)  # shows start folded: one line each
            linked = lib.linked_to(name, eps[0]["season"])
            if linked:
                g.setText(2, f"→ {linked}")
            else:
                g.setText(2, "not linked · Link show…")
                g.setForeground(2, QColor(c["muted"]))
                g.setToolTip(2, "Select the show and press 'Link show…' so episodes you watch here are marked on "
                                "AniList or Trakt")
            nxt = next((f for f in eps if not lib.progress_of(f["path"]).get("watched")), None)
            if nxt:
                g.setText(4, f"Next: S{nxt['season']:02d}E{nxt['episode']:02d}")
            for f in eps:
                g.addChild(file_row(f, f"S{f['season']:02d}E{f['episode']:02d}  ·  {f['name']}"))
            self.tree.addTopLevelItem(g)
        if movies:
            g = QTreeWidgetItem([f"Movies ({len(movies)})", "", "", "", ""])
            g.setFont(0, _bold(g.font(0)))
            g.setData(0, GROUP_ROLE, "local|movies")
            g.setData(0, OPEN_ROLE, len(movies) <= 10)
            for f in sorted(movies, key=lambda f: f["title"].lower()):
                g.addChild(file_row(f, f"{f['title']}" + (f" ({f['year']})" if f.get("year") else "")))
            self.tree.addTopLevelItem(g)
        if not folders:
            self.empty.setText("Add a folder to see your own TV shows and movies here. Videos you play in VLC or "
                               "other players are followed too.")
        elif text:
            self.empty.setText(f"No videos named '{text}' in your folders. (To add a show to your AniList list, "
                               "use Add show… in the other views.)")
        else:
            self.empty.setText("No videos found in these folders.")
        self.empty.setVisible(not files)

    def _play_local(self, path, series, season, episode, title):
        lib = self.w.lib
        mid = lib.map.get(show_key(series, season)) if series else None
        exact = lib.file_episode(path)   # downloaded from aniplus: its exact AniList episode, whatever the name
        if exact:
            mid, episode = exact
        if not os.path.exists(path):
            QMessageBox.warning(self, "Play", f"The file isn't there any more:\n{path}\n\nPress Rescan.")
            return
        self.w.status(f"Playing {title}…")
        if mid:
            self.w.play_file(path, mid, episode)
        else:
            self.w.play_file(path, None, None, "", title)

    def _fill_trakt(self, text: str):
        """TV shows and movies that aren't anime: the ones on this PC (play, mark watched - sent to Trakt) and
        the ones in your Trakt history, with Trakt's posters."""
        lib = self.w.lib
        c = self.w.colors
        shows_pc, movies_pc = lib.local_non_anime()
        rows = 0

        def group(name, key, open_):
            g = QTreeWidgetItem([name, "", "", "", ""])
            g.setFont(0, _bold(g.font(0)))
            g.setData(0, GROUP_ROLE, key)
            g.setData(0, OPEN_ROLE, open_)
            return g

        def watched(f):
            return bool(lib.progress_of(f["path"]).get("watched"))

        def file_row(f, label):
            pr = lib.progress_of(f["path"])
            pos, dur = pr.get("pos") or 0, pr.get("dur") or 0
            state = "✓ watched" if pr.get("watched") else (f"{_clock(pos)} / {_clock(dur)}" if pos > 5 and dur else "")
            row = QTreeWidgetItem([label, state, "", _size(f.get("size") or 0), "" if pr.get("watched") else
                                   ("Resume" if pos > 60 else "Play")])
            row.setData(0, ACTION_ROLE, ("play", f["path"], f["series"], f["season"], f["episode"], f["title"]))
            row.setToolTip(0, f"{f['path']}\nDouble-click to play")
            if pr.get("watched"):
                row.setForeground(1, QColor(c["success"]))
            return row

        # ---- shows: on this PC (by name) + Trakt history (by Trakt id)
        g_shows = group("TV shows", "trakt|shows", True)
        seen_ids = set()
        for name in sorted(shows_pc, key=str.lower):
            eps = sorted(shows_pc[name], key=lambda f: (f["season"], f["episode"]))
            t = lib.trakt_for_file(eps[0])
            if text and text not in name.lower() and text not in ((t or {}).get("title") or "").lower():
                continue
            tr = next((s for s in lib.trakt_shows if t and s.get("trakt") == t.get("trakt")), None)
            if t:
                seen_ids.add(t.get("trakt"))
            n_w = sum(1 for f in eps if watched(f))
            nxt = next((f for f in eps if not watched(f)), None)
            g = QTreeWidgetItem([(t or {}).get("title") or name, f"{n_w} / {len(eps)} on this PC watched",
                                 "→ Trakt" if t else "not linked · Link show…",
                                 ((tr or {}).get("last_watched_at") or "")[:10],
                                 f"Next: S{nxt['season']:02d}E{nxt['episode']:02d}" if nxt else "All watched"])
            g.setData(0, GROUP_ROLE, "local|show|" + name)
            g.setData(0, OPEN_ROLE, False)
            if not t:
                g.setForeground(2, QColor(c["muted"]))
                g.setToolTip(2, "Select it and press 'Link show…' to choose the Trakt show")
            for f in eps:
                g.addChild(file_row(f, f"S{f['season']:02d}E{f['episode']:02d}  ·  {f['name']}"))
            self._poster(g, "show", (t or {}).get("trakt"))
            g_shows.addChild(g)
            rows += 1
        for sh in lib.trakt_shows:
            if sh.get("trakt") in seen_ids or (text and text not in (sh.get("title") or "").lower()):
                continue
            nx = sh.get("next")
            has_next = bool(nx and nx.get("season") is not None)
            row = QTreeWidgetItem([f"{sh['title']} ({sh.get('year') or '?'})",
                                   f"{sh.get('completed') or 0} / {sh.get('aired') or '?'} on Trakt",
                                   {"returning series": "Airing", "ended": "Ended", "canceled": "Canceled"}.get(
                                       sh.get("status") or "", sh.get("status") or ""),
                                   (sh.get("last_watched_at") or "")[:10],
                                   (f"Next: S{nx['season']:02d}E{nx['number']:02d}" + (f" · {nx['title']}"
                                    if nx.get("title") else "")) if has_next else "Up to date"])
            row.setData(0, ACTION_ROLE, ("trakt", sh.get("slug")))
            row.setToolTip(0, "Not on this PC · double-click to open on Trakt")
            self._poster(row, "show", sh.get("trakt"))
            g_shows.addChild(row)
            rows += 1

        # ---- movies: on this PC + watched on Trakt
        g_movies = group("Movies", "trakt|movies", True)
        seen_ids = set()
        for f in sorted(movies_pc, key=lambda f: f["title"].lower()):
            t = lib.trakt_for_file(f)
            if text and text not in f["title"].lower():
                continue
            if t:
                seen_ids.add(t.get("trakt"))
            tm = next((m for m in lib.trakt_movies if t and m.get("trakt") == t.get("trakt")), None)
            row = file_row(f, f"{(t or {}).get('title') or f['title']} ({f.get('year') or '?'})")
            row.setText(2, "→ Trakt" if t else "not linked · Link…")
            row.setText(3, ((tm or {}).get("last_watched_at") or "")[:10] or _size(f.get("size") or 0))
            if not t:
                row.setForeground(2, QColor(c["muted"]))
            self._poster(row, "movie", (t or {}).get("trakt"))
            g_movies.addChild(row)
            rows += 1
        for m in lib.trakt_movies:
            if m.get("trakt") in seen_ids or (text and text not in (m.get("title") or "").lower()):
                continue
            row = QTreeWidgetItem([f"{m['title']} ({m.get('year') or '?'})", "✓ watched on Trakt", "",
                                   (m.get("last_watched_at") or "")[:10], ""])
            row.setForeground(1, QColor(c["success"]))
            row.setData(0, ACTION_ROLE, ("trakt_movie", m.get("slug")))
            row.setToolTip(0, "Not on this PC · double-click to open on Trakt")
            self._poster(row, "movie", m.get("trakt"))
            g_movies.addChild(row)
            rows += 1

        for g in (g_shows, g_movies):
            if g.childCount():
                g.setText(1, f"{g.childCount()}")
                self.tree.addTopLevelItem(g)

        # ---- Netflix: every profile's history (read nightly through the browser extension)
        nf = getattr(self.w, "netflix", None)
        if nf is not None:
            import time as _t
            for name, guids in sorted(nf.groups().items()):   # "דנה" and "דנה_1": one group
                profs = [nf.profiles[x] for x in guids]
                rows_nf = [r for r in nf.titles(guids, 60) if not text or text in r["name"].lower()]
                g = group(f"Netflix · {name}", "netflix|" + name, False)
                synced = _t.strftime("%d.%m %H:%M", _t.localtime(max(p.get("last_sync") or 0 for p in profs)))
                g.setText(1, f"{sum(len(p.get('items') or []) for p in profs)} watched")
                g.setText(3, f"synced {synced}")
                if len(guids) > 1:
                    g.setToolTip(0, "Netflix profiles " + ", ".join(p.get("name") or "?" for p in profs))
                err = next((p["error"] for p in profs if p.get("error")), "")
                note = next((p["note"] for p in profs if p.get("note")), "")
                if err:
                    g.setText(4, err[:60])
                    g.setForeground(4, QColor(c["danger"]))
                    g.setToolTip(4, err)
                elif note:
                    g.setText(4, note)
                    g.setForeground(4, QColor(c["muted"]))
                for r in rows_nf:
                    row = QTreeWidgetItem([r["name"], f"{r['count']} episode" + ("s" if r["count"] != 1 else "")
                                           if r["kind"] == "show" else "movie",
                                           r["season"], _t.strftime("%Y-%m-%d", _t.localtime(r["last"] / 1000)),
                                           r["latest"]])
                    row.setData(0, ACTION_ROLE, ("netflix", r["netflix_id"]))
                    row.setToolTip(0, "Double-click to open it on Netflix")
                    self._netflix_picture(row, r)
                    g.addChild(row)
                    rows += 1
                self.tree.addTopLevelItem(g)
        if not lib.trakt_signed_in:
            self.empty.setText("Connect Trakt (above) so what you watch here is marked there, with posters.")
        else:
            self.empty.setText("No TV shows or movies (not anime) on this PC or on Trakt yet." if not text
                               else f"Nothing matches '{text}'.")
        self.empty.setVisible(not rows)

    def _netflix_picture(self, row, r: dict):
        """A Netflix show / movie's picture: its Trakt poster when linked, else its AniList cover (anime)."""
        lib = self.w.lib
        if r["kind"] == "show":
            tk = lib.trakt_key_for(r["name"], 1)
        else:
            tk = "movie|" + r["name"].lower().strip()
        t = lib.trakt_map.get(tk) if tk else None
        if t and t.get("trakt"):
            self._poster(row, t["kind"], t["trakt"])
            return
        if r["kind"] == "show":
            mid = lib.map.get(show_key(r["name"], 1)) or lib._auto_match(r["name"], 1)
            cover = ((lib.media_for(mid) or {}).get("coverImage") or {}) if mid else {}
            self._poster(row, "", None, url=cover.get("medium") or cover.get("large"))

    def _poster(self, row, kind: str, trakt_id, url: str | None = None):
        """A small poster in front of the row: Trakt's (kind, id) or a given picture (loaded once, cached on disk)."""
        url = url or (self.w.lib.trakt_picture(kind, trakt_id, "poster") if trakt_id else None)
        if not url:
            return
        if not hasattr(self, "_images"):
            from pathlib import Path
            from show_page import Images, _Bus
            self._img_bus = _Bus()
            self._images = Images(Path(self.w.lib.data_dir) / "cache" / "img", self._img_bus)
            self.tree.setIconSize(QSize(28, 40))

        def got(pm, row=row):
            if pm.isNull():
                return
            try:
                row.setIcon(0, QIcon(pm.scaled(56, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            except RuntimeError:   # the row was replaced meanwhile (the list refreshes)
                pass
        self._images.get(url, got)


class AlsoAddDialog(QDialog):
    """"Black Clover also has: Season 2, Movie (2023) ..." - tick what to add (Planned)."""

    def __init__(self, parent, show: str, others: list[dict]):
        super().__init__(parent)
        from PySide6.QtWidgets import QCheckBox, QLabel, QVBoxLayout
        self.setWindowTitle("Also add?")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"<b>{show}</b> also has these, not on your list yet. Add them too (Planned)?"))
        self.boxes = []
        for m in others:
            name = m["title"].get("english") or m["title"].get("romaji") or ""
            when = "" if m.get("status") in ("FINISHED", "RELEASING", None) else "  (not out yet)"
            cb = QCheckBox(f"{m['label']}  ·  {name}{when}")
            cb.setChecked(False)
            lay.addWidget(cb)
            self.boxes.append((cb, m))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Add")
        bb.button(QDialogButtonBox.Cancel).setText("No thanks")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def chosen(self) -> list[dict]:
        return [m for cb, m in self.boxes if cb.isChecked()]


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
            elif not movie and series.isascii():  # an English/romaji name (e.g. from a file name): search it
                self.query.setText(series + ("" if (season or 1) == 1 else f" season {season}"))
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
