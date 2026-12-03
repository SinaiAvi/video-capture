"""Find page (sidebar "Find"): one search box for movies and series, in Hebrew or English, and where each can be
watched - this PC, Netflix in Israel, free and legal sites (find.py). "+ Watchlist" tells when one arrives."""

import webbrowser
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

import find
import torrents
from show_page import Images, _Bus, _rounded, run

POSTER = QSize(84, 126)
TOKEN_PAGE = "https://www.themoviedb.org/settings/api"


class Row(QFrame):
    def __init__(self, page, item: dict):
        super().__init__()
        self.page, self.item = page, item
        self.setObjectName("findRow")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 12, 12, 12)
        h.setSpacing(14)
        self.pic = QLabel()
        self.pic.setFixedSize(POSTER)
        self.pic.setStyleSheet("border-radius: 8px; background: rgba(127,127,127,0.15);")
        h.addWidget(self.pic, 0, Qt.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(4)
        h.addLayout(v, 1)
        name = item["title"] + (f"  ({item['year']})" if item.get("year") else "")
        t = QLabel(name + (f"   ·   {item['he']}" if item.get("he") and item["he"] != item["title"] else ""))
        t.setTextFormat(Qt.PlainText)
        t.setObjectName("findTitle")
        t.setWordWrap(True)
        v.addWidget(t)
        bits = ["Movie" if item["kind"] == "movie" else "Series", ", ".join(item["genres"][:3]),
                f"★ {item['rating']:.1f}" if item.get("rating") else ""]
        info = QLabel("   ·   ".join(b for b in bits if b))
        info.setObjectName("muted")
        v.addWidget(info)
        about = item.get("overview") or ""
        o = QLabel(about if len(about) <= 220 else about[:220].rsplit(" ", 1)[0] + "…")
        o.setTextFormat(Qt.PlainText)
        o.setWordWrap(True)
        v.addWidget(o)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(6)
        v.addLayout(self.buttons)
        v.addStretch()
        self.wait = QLabel("Looking where it is…")
        self.wait.setObjectName("muted")
        files = find.on_pc(page.lib, item)
        f = find.next_file(page.lib, files)
        if f:
            text = "▶  On this PC"
            if item["kind"] == "show":
                text += f": S{f.get('season') or 1:02d}E{f.get('episode') or 0:02d}  ({len(files)} here)"
            self._button(text, lambda: page.w.play_file(f["path"]), primary=True)
        self.buttons.addWidget(self.wait)
        self.buttons.addStretch()
        self.want = QPushButton()
        self.want.clicked.connect(self._want)
        self.buttons.addWidget(self.want)
        self._want_text()
        if item.get("poster"):
            page.images.get(item["poster"], self._poster)

    def _button(self, text, fn, primary=False, tip="", at=None):
        b = QPushButton(text.replace("&", "&&"))
        if primary:
            b.setObjectName("primary")
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda _=False: fn())
        self.buttons.insertWidget(self.buttons.count() if at is None else at, b)
        return b

    def set_sources(self, res, err):
        self.wait.hide()
        at = self.buttons.indexOf(self.wait)
        for text, url, sure in res or []:
            tip = url if sure == "yes" else "Opens the page - not confirmed that it can be watched in Israel"
            self._button(text, lambda u=url: webbrowser.open(u), primary=sure == "yes", tip=tip, at=at)
            at += 1
            if url.startswith("https://archive.org/details/"):
                self._button("Download", lambda u=url: self.page.add_torrent(u), tip="Free to download (torrent)", at=at)
                at += 1
        if not res:
            self.wait.setText("Couldn't check" if err else "Not on Netflix in Israel or the free sites now")
            self.wait.show()

    def _want(self):
        self.page.finder.toggle_want(self.item)
        self._want_text()
        self.page.update_bar()

    def _want_text(self):
        on = self.page.finder.wanted(self.item)
        self.want.setText("✓ Watchlist" if on else "+ Watchlist")
        self.want.setToolTip("Remove from the watchlist" if on else "Tells you when it comes to Netflix in Israel or a free site")

    def _poster(self, pm):
        if not pm.isNull():
            self.pic.setPixmap(_rounded(pm.scaled(POSTER, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation),
                                        POSTER, 8))


class FindPage(QWidget):
    """window: the MainWindow (gives .lib, .colors, .play_file(), .notify(), .status())."""

    def __init__(self, window):
        super().__init__()
        self.w, self.lib = window, window.lib
        self.bus = _Bus()
        self.images = Images(Path(self.lib.data_dir) / "cache" / "img", self.bus)
        self.finder = find.Finder(Path(self.lib.data_dir),
                                  lambda: self.lib.trakt_factory(self.lib.trakt_client_id))
        self._asked = 0              # only the newest search's answer is shown
        self._checking = False
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        top = QHBoxLayout()
        self.box = QLineEdit()
        self.box.setPlaceholderText("Movie or series, in Hebrew or English - or paste a torrent link / magnet")
        self.box.setClearButtonEnabled(True)
        self.box.returnPressed.connect(self.search)
        top.addWidget(self.box, 1)
        self.go = QPushButton("Search")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.search)
        top.addWidget(self.go)
        self.list_btn = QPushButton()
        self.list_btn.clicked.connect(self.show_watchlist)
        top.addWidget(self.list_btn)
        self.tmdb_btn = QPushButton("Check Netflix Israel…")
        self.tmdb_btn.setToolTip("Confirm what is on Netflix in Israel (a free TMDB token, once)")
        self.tmdb_btn.clicked.connect(self.connect_tmdb)
        top.addWidget(self.tmdb_btn)
        v.addLayout(top)
        self.note = QLabel()
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        v.addWidget(self.note)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        v.addWidget(self.scroll, 1)
        self.rows: list[Row] = []
        self.recolor()
        self.update_bar()
        self._show([], "")

    def recolor(self):
        c = self.w.colors
        self.setStyleSheet(f"""
            QScrollArea, QWidget#findBody {{ background: transparent; }}
            QFrame#findRow {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px; }}
            QLabel#findTitle {{ font-size: 16px; font-weight: 700; }}
        """)

    def opened(self):
        self.box.setFocus()
        self.box.selectAll()

    def update_bar(self):
        n = len(self.finder.want)
        self.list_btn.setText(f"Watchlist ({n})" if n else "Watchlist")
        self.tmdb_btn.setVisible(not self.finder.token)

    def search(self):
        text = self.box.text().strip()
        if not text:
            return
        if torrents.is_link(text):
            self.add_torrent(text)
            return
        if not self.lib.trakt_client_id:
            self._show([], "Connect Trakt first (Library → Trakt): the titles come from there.")
            return
        self._asked += 1
        n = self._asked
        self._show([], "Searching…")

        def done(items, err):
            if n == self._asked:
                self._show(items or [], f"Search failed: {err}" if err else
                           " ".join(self.finder.notes) or ("" if items else "Nothing found with that name."))
        run(self.bus, lambda: self.finder.search(text), done)

    def add_torrent(self, link: str):
        """Checks that the title is free to share, then downloads it (torrents.py)."""
        self.note.setText("Checking the link…")
        self.note.show()

        def done(src, err):
            self.note.setText(str(err) if err else torrents.add(self.w.m, src) + " See Downloads.")
            if not err and self.box.text().strip() == link:
                self.box.clear()
        run(self.bus, lambda: torrents.resolve(link), done)

    def show_watchlist(self):
        self._asked += 1
        want = sorted(self.finder.want, key=lambda w: -w.get("added", 0))
        self._show(want, "" if want else "Your watchlist is empty. Search for something and press + Watchlist.")

    def _show(self, items: list, note: str):
        if items and self.finder.token:
            note = (note + "  " if note else "") + "Availability in Israel: JustWatch, through TMDB."
        self.note.setText(note)
        self.note.setVisible(bool(note))
        body = QWidget()
        body.setObjectName("findBody")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 8, 0)
        v.setSpacing(10)
        self.rows = [Row(self, i) for i in items]
        for r in self.rows:
            v.addWidget(r)
            run(self.bus, lambda i=r.item: self.finder.sources(i), r.set_sources)
        v.addStretch()
        self.scroll.setWidget(body)

    # ------------------------------------------------------------------ Netflix in Israel (TMDB) + watchlist
    def connect_tmdb(self):
        webbrowser.open(TOKEN_PAGE)
        token, ok = QInputDialog.getText(
            self, "Check Netflix Israel", "TMDB knows what is on Netflix in Israel. It's free:\n\n"
            "1. Sign in or create an account on the page that just opened.\n"
            "2. Request an API key for personal use.\n"
            "3. Copy the \"API Read Access Token\" (the long one) and paste it here:", QLineEdit.Password)
        if not ok or not token.strip():
            return
        self.note.setText("Checking the token…")
        self.note.show()

        def done(_res, err):
            self.update_bar()
            if err:
                self.note.setText(str(err))
            elif self.rows:
                self._show([r.item for r in self.rows], "Connected.")
            else:
                self.note.setText("Connected. Searches now show what is on Netflix in Israel.")
        run(self.bus, lambda: self.finder.connect_tmdb(token), done)

    def check_watchlist(self):
        """Once a day (the window's 5-minute timer asks)."""
        if self._checking or not self.finder.due():
            return
        self._checking = True

        def done(state, err):
            self._checking = False
            if err:
                return
            for item, where in self.finder.apply_check(state):
                self.w.notify("On your watchlist", f"{item['title']} is now on {where}", False)
        run(self.bus, self.finder.ask, done)
