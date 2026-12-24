"""Main window (PySide6): sidebar with Captured / Downloads / Finished, grouped lists,
progress bars, tray icon and notifications. All logic lives in manager.Manager."""

import os
import threading
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QPainter, QPainterPath, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QHBoxLayout, QHeaderView, QLabel,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QStackedLayout, QStackedWidget,
                               QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from shiboken6 import isValid

import naming
import theme
from logs import log
from config import get as setting, in_schedule
from fmt import fmt_duration, fmt_size, fmt_speed
from gui_dialogs import DetailsDialog, DownloadDialog, SettingsDialog, confirm_remove
from manager import Manager
import tray_menu
from tray import TrayIcon
from library import Library
from library_page import LibraryPage

ID_ROLE = Qt.UserRole
PROGRESS_ROLE = Qt.UserRole + 1

PAGES = {
    "captured": ("Captured", "link", ["Title", "Quality", "Length", "Site", "Captured", "Status"],
                 [300, 110, 70, 130, 75, 230]),
    "downloads": ("Downloads", "download", ["Name", "Quality", "Progress", "Speed", "Time left", "Status"],
                  [260, 120, 250, 85, 75, 170]),
    "finished": ("Finished", "check", ["Name", "Quality", "Size", "Length", "Finished", "Folder"],
                 [280, 120, 85, 65, 100, 240]),
}
EMPTY = {
    "captured": ("No videos captured yet", "Open a video page in Chrome or Edge and press play.\n"
                                           "New videos appear here and a download window pops up."),
    "downloads": ("Nothing downloading", "Downloads you start appear here with their progress."),
    "finished": ("No finished downloads yet", "Verified videos are listed here, with their check results."),
}
ACTIONS = {  # page -> toolbar actions
    "captured": ["download", "copy", "recheck", "details", "remove", "clear"],
    "downloads": ["pause", "resume", "folder", "details", "remove", "clear"],
    "finished": ["play", "folder", "details", "remove", "clear"],
    "library": [],  # the Library page has its own buttons
    "home": [],
    "auto": [],
    "stats": [],
    "find": [],
}
ACTION_INFO = {  # key -> (label, icon, tooltip)
    "download": ("Download", "download", "Open the download window for the selected video"),
    "copy": ("Copy URL", "copy", "Copy the stream address"),
    "recheck": ("Re-check", "refresh", "Read the stream again (qualities, length)"),
    "details": ("Details", "info", "Everything known about this item"),
    "remove": ("Remove", "delete", "Remove from the list"),
    "clear": ("Clear", "clear", "Remove everything on this page"),
    "pause": ("Pause", "pause", "Stop downloading; downloaded pieces are kept"),
    "resume": ("Resume", "play", "Continue from the pieces already downloaded"),
    "folder": ("Open folder", "folder", "Show the file in Explorer"),
    "play": ("Play", "play", "Play in the built-in player - the episode is marked watched near the end"),
}


# ====================================================================== progress bar cell
class ProgressDelegate(QStyledItemDelegate):
    def __init__(self, window):
        super().__init__(window)
        self.w = window

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        data = index.data(PROGRESS_ROLE)
        if not data:
            return super().paint(painter, option, index)
        c = self.w.colors
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        QApplication.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        frac, text, kind = data
        r = option.rect.adjusted(6, 0, -10, 0)
        bar = QRectF(r.x(), r.center().y() - 10, r.width(), 20)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(bar, 10, 10)
        painter.fillPath(path, QColor(c["track"]))
        f = QFont(option.font)
        f.setPointSizeF(8.8)
        painter.setFont(f)
        text_rect = bar.adjusted(10, 0, -10, 0)
        painter.setPen(QColor(c["text"]))
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignHCenter, text)
        if frac > 0:
            fill = QRectF(bar.x(), bar.y(), max(20.0, bar.width() * min(1.0, frac)), bar.height())
            fp = QPainterPath()
            fp.addRoundedRect(fill, 10, 10)
            color = {"active": c["accent"], "done": c["success"], "failed": c["danger"],
                     "paused": c["warn"]}.get(kind, c["muted"])
            col = QColor(color)
            if kind in ("queued",):
                col.setAlpha(150)
            painter.fillPath(fp, col)
            # the part of the text over the filled bar is drawn in the contrast color - always readable
            painter.setClipPath(fp)
            painter.setPen(QColor(c["accent_text"]))
            painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignHCenter, text)
        painter.restore()

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        return QSize(s.width(), max(s.height(), 34))


# ====================================================================== sidebar button
class NavButton(QPushButton):
    def __init__(self, text: str, icon_name: str, colors: dict):
        super().__init__()
        self.setObjectName("nav")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.icon_name = icon_name
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(10)
        self.ic = QLabel()
        self.tx = QLabel(text)
        self.badge = QLabel("0")
        self.badge.setObjectName("badge")
        self.badge.setFixedHeight(20)
        self.badge.setAlignment(Qt.AlignCenter)
        for w in (self.ic, self.tx, self.badge):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self.ic)
        lay.addWidget(self.tx)
        lay.addStretch()
        lay.addWidget(self.badge)
        self.setMinimumHeight(40)
        self.recolor(colors)

    def recolor(self, colors: dict):
        self.ic.setPixmap(theme.icon(self.icon_name, colors["text"], 18).pixmap(18, 18))

    def set_count(self, n: int):
        self.badge.setText(str(n))
        self.badge.setVisible(n > 0)


# ====================================================================== main window
class MainWindow(QMainWindow):
    def __init__(self, port: int | None = None, **manager_kwargs):
        super().__init__()
        self.setWindowTitle("Video Capture")
        self.resize(1280, 720)            # (window_fit cuts it to 2/3 of the screen)
        self.setMinimumSize(560, 380)     # button rows wrap, lists scroll: it can be made small
        self.rows: dict[str, tuple[str, QTreeWidgetItem]] = {}  # item id -> (page, row)
        self.groups: dict[tuple[str, str], QTreeWidgetItem] = {}
        self.dialogs: list[DownloadDialog] = []
        kwargs = dict(manager_kwargs)
        if port is not None:
            kwargs["port"] = port
        self.m = Manager(listener=self, **kwargs)
        self.lib = Library(Path(self.m.settings_file).parent, listener=self,
                           client_id=str(self.m.settings.get("anilist_client_id") or os.environ.get(
                               "ANILIST_CLIENT_ID", "")),
                           trakt_client_id=str(self.m.settings.get("trakt_client_id") or ""))
        from auto_download import AutoDownloader
        self.auto = AutoDownloader(self)               # new episodes of "auto" shows, inside the schedule
        self._auto_timer = QTimer(self)
        self._auto_timer.timeout.connect(self.auto.tick)
        self._auto_timer.start(60_000)
        QTimer.singleShot(30_000, self.auto.tick)
        import intro_detect   # openings / endings found in the files themselves
        from paths import DATA_DIR as _data
        self.intro_store = intro_detect.Store(_data)
        if isinstance(getattr(self.m, "finish_hooks", None), list):
            self.m.finish_hooks.append(self._intro_after_download)
        import netflix   # every Netflix profile's history, read nightly through the browser extension
        from paths import DATA_DIR
        self.netflix = netflix.NetflixHistory(DATA_DIR, str(setting(self.m.settings, "netflix_from")))
        self.lib.on_trakt_linked = lambda: self.lib.netflix_import(*self.netflix.watched())
        self.lib.netflix_mode = lambda: str(setting(self.m.settings, "netflix_push"))
        try:   # once: past watches (this PC, every Netflix profile) into the watch log, for the year in review
            n = self.lib.fill_watch_log(self.netflix)
            if n:
                log.info("watch log: %d earlier watches added", n)
        except Exception:   # noqa: BLE001
            log.exception("watch log fill")
        self._netflix_timer = QTimer(self)
        self._netflix_timer.timeout.connect(self._netflix_tick)
        self._netflix_timer.timeout.connect(self._backup_tick)
        self._netflix_timer.timeout.connect(lambda: self.find_page.check_watchlist())
        self._netflix_timer.start(5 * 60 * 1000)
        QTimer.singleShot(90_000, self._netflix_tick)
        import browser   # Chrome doesn't need to be open: started for the extension's work, closed after
        self.chrome = browser.ChromeKeeper(lambda: bool(setting(self.m.settings, "chrome_on_demand")))
        self._chrome_timer = QTimer(self)
        self._chrome_timer.timeout.connect(self._chrome_tick)
        self._chrome_timer.start(20_000)
        from phone_link import PhoneLink
        self.phone = PhoneLink(self)                   # the Anime Tracker phone app (Settings → Phone)
        naming.EXACT = self.lib.exact_numbers          # aniplus downloads named with AniList's numbering
        self.lib.downloaded(self.m.items)               # remember which AniList episode each download is
        QTimer.singleShot(3000, self.m.clear_downloaded_captures)   # leftovers of episodes already downloaded
        import upscale   # 4K copies (upscale.py): say when one is ready; go on with unfinished ones
        upscale.on_finished.append(lambda p: self.status(f"4K copy ready: {Path(p).name}"))
        QTimer.singleShot(10_000, lambda: upscale.resume_pending(self.m.settings, self.m.save_settings))
        back = self.m.settings.pop("hz_restore", None)   # a player closed while the screen's Hz was switched
        if back:
            try:
                import display_hz
                display_hz.set_hz(back[0], int(back[1]), keep=False)
                self.m.save_settings()
            except Exception:  # noqa: BLE001
                pass
        self.players = []
        self.colors = theme.DARK if setting(self.m.settings, "theme") == "dark" else theme.LIGHT
        import scrobble
        self.scrobbler = scrobble.Scrobbler(self.lib, enabled=lambda: bool(setting(self.m.settings, "trakt_scrobble")))
        self.lib.scrobbler = self.scrobbler
        ico = self._tray_icon_file()
        self.tray = TrayIcon("Video Capture", ico)
        import window_fit
        window_fit.set_class_icon_file(ico)   # (never Windows' plain program symbol in the taskbar)
        self._tray_menu_at = 0.0
        self._closing = False
        self._build()
        self.apply_theme()
        self.m.start()
        self.phone.apply()
        # catch up on aniplus pages of earlier captures/downloads whose show isn't known yet (e.g. pages
        # read by an older version that dropped shows without an AniList id on aniplus)
        unknown = []
        for it in reversed(self.m.items):
            url = it.get("pageUrl") or ""
            m = re.match(r"^https://(?:www\.)?aniplus\.co/episode/(\d+)", url)
            if m and m.group(1) not in self.lib.episode_ids and url not in unknown:
                unknown.append(url)
        for url in unknown[:5]:
            self.lib.learn_url(url)
        self._update_counts()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(250)
        if self.lib.signed_in:
            self.lib.sync()
        if self.lib.trakt_signed_in:
            self.lib.trakt_refresh()
        for eps in list(self.lib.urls.values()):  # aniplus pages seen before: learn their exact links
            for u in eps.values():
                self.lib.learn_url(u)
        self._lib_sync_timer = QTimer(self)  # pick up changes made on the phone / website
        self._lib_sync_timer.timeout.connect(lambda: (self.lib.signed_in and self.lib.sync(),
                                                      self.lib.trakt_signed_in and self.lib.trakt_refresh()))
        self._lib_sync_timer.start(10 * 60 * 1000)
        # follow VLC and other players (window titles + VLC's recent files), off the GUI thread
        from local_library import PlayerWatcher, vlc_recent
        from downloader import find_tool
        self.watcher = PlayerWatcher(lambda name: self.lib.resolve_name(name, self.m.items), find_tool("ffprobe"),
                                     vlc_seen=self.lib.vlc_start(vlc_recent()))
        self._watch_busy = False
        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self._watch_players)
        self._watch_timer.start(5000)
        if self.lib.local_folders:
            self.lib.rescan()

    # ------------------------------------------------------------------ layout
    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(230)
        self.side = side
        sv = QVBoxLayout(side)
        self.side_layout = sv
        sv.setContentsMargins(14, 18, 14, 14)
        sv.setSpacing(4)
        logo_row = QHBoxLayout()
        self.logo = QLabel()
        name = QLabel("Video Capture")
        name.setObjectName("appName")
        self.app_name = name
        logo_row.addWidget(self.logo)
        logo_row.addWidget(name)
        logo_row.addStretch()
        sv.addLayout(logo_row)
        sv.addSpacing(18)
        self.nav: dict[str, NavButton] = {}
        group = QButtonGroup(self)
        hb = NavButton("Home", "home", self.colors)
        hb.clicked.connect(lambda _=False: self.show_page("home"))
        group.addButton(hb)
        sv.addWidget(hb)
        self.nav["home"] = hb
        fb = NavButton("Find", "search", self.colors)
        fb.clicked.connect(lambda _=False: self.show_page("find"))
        group.addButton(fb)
        sv.addWidget(fb)
        self.nav["find"] = fb
        sb = NavButton("Stats", "stats", self.colors)
        sb.clicked.connect(lambda _=False: self.show_page("stats"))
        group.addButton(sb)
        sv.addWidget(sb)
        self.nav["stats"] = sb
        ab = NavButton("Auto-download", "sync", self.colors)
        ab.clicked.connect(lambda _=False: self.show_page("auto"))
        self.nav["auto"] = ab
        self._auto_nav = ab
        lb = NavButton("Library", "library", self.colors)
        lb.clicked.connect(lambda _=False: self.show_page("library"))
        group.addButton(lb)
        sv.addWidget(lb)
        sv.addSpacing(6)
        self.nav["library"] = lb
        group.addButton(ab)   # under Library, above the download lists
        sv.addWidget(ab)
        for key, (label, ic, _, _) in PAGES.items():
            b = NavButton(label, ic, self.colors)
            b.clicked.connect(lambda _=False, k=key: self.show_page(k))
            group.addButton(b)
            sv.addWidget(b)
            self.nav[key] = b
        sv.addStretch()
        self.conn = QLabel()
        self.conn.setObjectName("statusPill")
        self.conn.setWordWrap(True)
        sv.addWidget(self.conn)
        sv.addSpacing(8)
        self.settings_btn = QPushButton("  Settings")
        self.settings_btn.setObjectName("nav")
        self.settings_btn.setCursor(Qt.PointingHandCursor)
        self.settings_btn.clicked.connect(self.open_settings)
        sv.addWidget(self.settings_btn)
        h.addWidget(side)

        content = QWidget()
        content.setObjectName("content")
        cv = QVBoxLayout(content)
        cv.setContentsMargins(26, 20, 26, 18)
        cv.setSpacing(12)
        self.content_layout = cv
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.titles_layout = titles
        self.page_title = QLabel()
        self.page_title.setObjectName("pageTitle")
        self.subtitle = QLabel()
        self.subtitle.setObjectName("subtitle")
        titles.addWidget(self.page_title)
        titles.addWidget(self.subtitle)
        head.addLayout(titles)
        head.addStretch()
        self.action_bar = QHBoxLayout()
        self.action_bar.setSpacing(2)
        head.addLayout(self.action_bar)
        cv.addLayout(head)

        self.stack = QStackedWidget()
        self.trees: dict[str, QTreeWidget] = {}
        self.page_stacks: dict[str, QStackedLayout] = {}
        for key, (_, _, cols, widths) in PAGES.items():
            page = QWidget()
            st = QStackedLayout(page)
            tree = QTreeWidget()
            tree.setColumnCount(len(cols))
            tree.setHeaderLabels(cols)
            tree.setRootIsDecorated(key != "captured")
            tree.setIndentation(18 if key != "captured" else 0)
            tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
            tree.setUniformRowHeights(True)
            tree.setAllColumnsShowFocus(True)
            tree.setContextMenuPolicy(Qt.CustomContextMenu)
            tree.customContextMenuRequested.connect(lambda pos, k=key: self._context_menu(k, pos))
            tree.itemDoubleClicked.connect(lambda *_, k=key: self._double_click(k))
            tree.itemSelectionChanged.connect(self._update_actions)
            hdr = tree.header()
            hdr.setStretchLastSection(False)
            hdr.setSectionResizeMode(QHeaderView.Interactive)
            for i, w in enumerate(widths):
                tree.setColumnWidth(i, w)
            hdr.setSectionResizeMode(0, QHeaderView.Stretch)  # the name takes the free space - no side scrolling
            hdr.setMinimumSectionSize(60)
            if key == "downloads":
                tree.setItemDelegateForColumn(2, ProgressDelegate(self))
            st.addWidget(tree)
            empty = QWidget()
            ev = QVBoxLayout(empty)
            ev.addStretch()
            t1, t2 = QLabel(EMPTY[key][0]), QLabel(EMPTY[key][1])
            t1.setObjectName("emptyTitle")
            t2.setObjectName("emptyText")
            for t in (t1, t2):
                t.setAlignment(Qt.AlignCenter)
                ev.addWidget(t)
            ev.addStretch()
            st.addWidget(empty)
            self.stack.addWidget(page)
            self.trees[key], self.page_stacks[key] = tree, st
        self.library_page = LibraryPage(self)
        self.stack.addWidget(self.library_page)  # index len(PAGES)
        from home_page import HomePage
        self.home_page = HomePage(self)
        self.stack.addWidget(self.home_page)  # index len(PAGES) + 1
        from auto_page import AutoPage
        self.auto_page = AutoPage(self)
        self.stack.addWidget(self.auto_page)  # index len(PAGES) + 2
        from stats_page import StatsPage
        self.stats_page = StatsPage(self)
        self.stack.addWidget(self.stats_page)  # index len(PAGES) + 3
        from find_page import FindPage
        self.find_page = FindPage(self)
        self.stack.addWidget(self.find_page)  # index len(PAGES) + 4
        cv.addWidget(self.stack)
        from upscale_bar import UpscaleBar
        self.upscale_bar = UpscaleBar(self)   # 4K copies being made (hidden when none)
        cv.addWidget(self.upscale_bar)
        self.footer = QLabel()
        self.footer.setObjectName("muted")
        cv.addWidget(self.footer)
        h.addWidget(content, 1)

        QShortcut(QKeySequence.Delete, self, activated=lambda: self.do_action("remove"))
        self.page = "home"
        self.nav["home"].setChecked(True)
        self.show_page("home")

    def apply_theme(self):
        self.colors = theme.DARK if setting(self.m.settings, "theme") == "dark" else theme.LIGHT
        app = QApplication.instance()
        app.setPalette(theme.palette(self.colors))   # not Windows' light/dark setting
        app.setStyleSheet(theme.stylesheet(self.colors))
        self.logo.setPixmap(theme.icon("video", self.colors["accent"], 24).pixmap(24, 24))
        self.settings_btn.setIcon(theme.icon("settings", self.colors["text"], 18))
        for b in self.nav.values():
            b.recolor(self.colors)
        self._build_actions()
        for tree in self.trees.values():
            tree.viewport().update()
        if hasattr(self, "library_page"):
            self.library_page.recolor()
        if hasattr(self, "home_page"):
            self.home_page.recolor()
            self.home_page.refresh()
        if hasattr(self, "stats_page"):
            self.stats_page.recolor()
            self.stats_page.refresh()
        if hasattr(self, "find_page"):
            self.find_page.recolor()

    def _build_actions(self):
        while self.action_bar.count():
            w = self.action_bar.takeAt(0).widget()
            if w:
                w.hide()  # hide now; deleteLater only frees it on the next event loop pass
                w.deleteLater()
        self.action_buttons = {}
        for key in ACTIONS[self.page]:
            label, ic, tip = ACTION_INFO[key]
            b = QToolButton()
            b.setObjectName("action")
            b.setText(label)
            b.setIcon(theme.icon(ic, self.colors["danger"] if key == "remove" else self.colors["text"], 18))
            b.setToolButtonStyle(Qt.ToolButtonIconOnly if getattr(self, "_narrow", False)
                                 else Qt.ToolButtonTextBesideIcon)
            b.setToolTip(f"{label} - {tip}" if tip else label)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.do_action(k))
            self.action_bar.addWidget(b)
            self.action_buttons[key] = b
        self._update_actions()

    # ------------------------------------------------------------------ fits the window's size
    # This PC's 4K screen at 300 % is 1365 x 672 points (maximized); a normal window (2/3) is ~910 x 448.
    NARROW_W, SHORT_H = 1150, 560

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit_layout()

    def _fit_layout(self):
        """Narrow window: the sidebar shows icons only (tooltips name them) and the page's toolbar too. Short
        window: the page title and its counts share one line, smaller margins - the lists keep the room."""
        if not hasattr(self, "side"):
            return
        narrow, short = self.width() < self.NARROW_W, self.height() < self.SHORT_H
        if (narrow, short) == getattr(self, "_fit_state", None):
            return
        self._fit_state = (narrow, short)
        self._narrow = narrow
        self.side.setFixedWidth(64 if narrow else 230)
        self.side_layout.setContentsMargins(8 if narrow else 14, 14 if narrow else 18, 8 if narrow else 14,
                                            10 if narrow else 14)
        self.app_name.setVisible(not narrow)
        for b in self.nav.values():
            b.tx.setVisible(not narrow)
            b.setToolTip(b.tx.text() if narrow else "")
            b.layout().setContentsMargins(12 if narrow else 10, 0, 6 if narrow else 10, 0)
        self.settings_btn.setText("" if narrow else "  Settings")
        self.settings_btn.setToolTip("Settings" if narrow else "")
        self.conn.setVisible(not narrow)
        self.content_layout.setContentsMargins(*((14, 8, 14, 8) if short else (26, 20, 26, 18)))
        self.content_layout.setSpacing(6 if short else 12)
        from PySide6.QtWidgets import QBoxLayout
        self.titles_layout.setDirection(QBoxLayout.LeftToRight if short else QBoxLayout.TopToBottom)
        self.titles_layout.setSpacing(12 if short else 0)
        self.page_title.setStyleSheet("font-size: 15pt;" if short else "")
        self.subtitle.setAlignment((Qt.AlignLeft | Qt.AlignVCenter) if short else (Qt.AlignLeft | Qt.AlignTop))
        for b in getattr(self, "action_buttons", {}).values():
            b.setToolButtonStyle(Qt.ToolButtonIconOnly if narrow else Qt.ToolButtonTextBesideIcon)
        for page in ("library_page", "auto_page", "stats_page", "home_page"):
            fit = getattr(getattr(self, page, None), "fit", None)
            if fit:
                fit(narrow, short)

    def show_page(self, key: str):
        self.page = key
        self.nav[key].setChecked(True)
        if key == "auto":
            self.stack.setCurrentIndex(len(PAGES) + 2)
            self.page_title.setText("Auto-download")
            self._build_actions()
            self.auto_page.refresh()
            self._update_header()
            return
        if key == "find":
            self.stack.setCurrentIndex(len(PAGES) + 4)
            self.page_title.setText("Find")
            self._build_actions()
            self._update_header()
            self.find_page.opened()
            return
        if key == "stats":
            self.stack.setCurrentIndex(len(PAGES) + 3)
            self.page_title.setText("Stats")
            self._build_actions()
            self.stats_page.refresh()
            self._update_header()
            return
        if key == "home":
            self.stack.setCurrentIndex(len(PAGES) + 1)
            self.page_title.setText("Home")
            self._build_actions()
            self.home_page.refresh()
            self._update_header()
            return
        if key == "library":
            self.stack.setCurrentIndex(len(PAGES))
            self.page_title.setText("Library")
            self._build_actions()
            self.library_page.refresh()
            self._update_header()
            return
        self.stack.setCurrentIndex(list(PAGES).index(key))
        self.page_title.setText(PAGES[key][0])
        self._build_actions()
        self._update_empty(key)
        self._update_header()

    # ------------------------------------------------------------------ manager events
    def item_changed(self, item: dict):
        page = self.m.tab_for(item)
        old = self.rows.get(item["id"])
        if old and (page is None or old[0] != page or (page != "captured" and
                                                         old[1].parent() is not self._group_row(page, item, False))):
            self._remove_row(item["id"])
            old = None
        if item.get("pageUrl") and item.get("pageTitle"):
            self.lib.note_page(item["pageUrl"], item["pageTitle"])  # learn aniplus episode links
        if item.get("job_state") == "done":
            self.lib.downloaded([item])   # remember its exact AniList episode (whatever the file is called)
            QTimer.singleShot(0, lambda u=item.get("pageUrl"): self.m.clear_downloaded_captures(u))
        if page == "finished" and self.page == "library":
            QTimer.singleShot(0, self.library_page.refresh)
        if page is None:
            return
        if old:
            self._fill(old[1], item, page)
            return
        tree = self.trees[page]
        row = QTreeWidgetItem()
        row.setData(0, ID_ROLE, item["id"])
        self._fill(row, item, page)
        if page == "captured":
            tree.insertTopLevelItem(0, row)
        else:
            self._group_row(page, item, True).addChild(row)
        self.rows[item["id"]] = (page, row)
        self._update_group_label(page, row.parent())
        self._update_counts()

    def item_removed(self, item: dict):
        self._remove_row(item["id"])

    def ask_download(self, item: dict, already: list[dict]):
        if self.auto.owns(item):   # auto-download is trying this page's servers: it decides, no window
            return
        page = item.get("pageUrl")
        same = next((x for x in self.open_dialogs() if page and x.item.get("pageUrl") == page), None)
        if same is not None:   # another server of the same episode: one window compares them
            same.add_server(item)
            same.raise_()
            return
        d = DownloadDialog(self, item, self.m.settings, self._queue, already)
        # Closed popups are deleted by Qt (WA_DeleteOnClose): forget them as soon as that happens,
        # and never touch a deleted one (that crashed every later popup).
        d.destroyed.connect(lambda *_, ref=d: self._forget_dialog(ref))
        self.dialogs = [x for x in self.dialogs if isValid(x)] + [d]
        d.show()
        d.raise_()
        d.activateWindow()

    def _forget_dialog(self, d):
        self.dialogs = [x for x in self.dialogs if x is not d and isValid(x)]

    def open_dialogs(self) -> list:
        """Download popups that are currently open."""
        return [x for x in self.dialogs if isValid(x) and x.isVisible()]

    def status(self, text: str):
        self.footer.setText(text)

    def notify(self, title: str, text: str, error: bool):
        if setting(self.m.settings, "notify"):
            self.tray.notify(title, text, error)

    # ------------------------------------------------------------------ rows
    def _group_row(self, page: str, item: dict, create: bool):
        label = self.m.group(item)
        key = (page, label)
        g = self.groups.get(key)
        if g is None and create:
            g = QTreeWidgetItem([label])
            g.setFirstColumnSpanned(True)
            f = g.font(0)
            f.setBold(True)
            g.setFont(0, f)
            g.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.trees[page].insertTopLevelItem(0, g)
            g.setExpanded(True)
            self.groups[key] = g
        return g

    def _update_group_label(self, page: str, g):
        if g is None:
            return
        label = next(k[1] for k, v in self.groups.items() if v is g)
        g.setText(0, f"{label}   ·   {g.childCount()}")
        g.setForeground(0, QColor(self.colors["muted"]))

    def _remove_row(self, item_id: str):
        entry = self.rows.pop(item_id, None)
        if not entry:
            return
        page, row = entry
        parent = row.parent()
        if parent:
            parent.removeChild(row)
            if parent.childCount() == 0:
                tree = self.trees[page]
                tree.takeTopLevelItem(tree.indexOfTopLevelItem(parent))
                self.groups = {k: v for k, v in self.groups.items() if v is not parent}
            else:
                self._update_group_label(page, parent)
        else:
            tree = self.trees[page]
            tree.takeTopLevelItem(tree.indexOfTopLevelItem(row))
        self._update_counts()

    def _fill(self, row: QTreeWidgetItem, item: dict, page: str):
        info = item.get("info") or {}
        c = self.colors
        if page == "captured":
            t = time.strftime("%H:%M", time.localtime(item["time"] / 1000)) if item.get("time") else ""
            site = urlparse(item.get("pageUrl", "")).netloc or urlparse(item["url"]).netloc
            quality = length = ""
            if info.get("qualities"):
                qs = info["qualities"]
                quality = qs[0]["label"].split(" · ")[0] + (f"  +{len(qs) - 1}" if len(qs) > 1 else "")
            if info.get("live"):
                length = "Live"
            elif info.get("duration"):
                length = fmt_duration(info["duration"])
            elif item.get("size"):
                length = fmt_size(item["size"])
            title = naming.strip_site(item.get("pageTitle") or "", item.get("pageUrl", "")) or item["url"]
            vals = [title, quality, length, site, t, item.get("status", "")]
            status_col = 5
        else:
            job = item["job"]
            q = " · ".join(job["quality"]["label"].split(" · ")[:2])
            name = Path(job["output"]).name
            if page == "downloads":
                prog = item.get("progress") or {}
                done = prog.get("done", 0)
                total = prog.get("total") or job.get("estimate") or 0
                state = item.get("job_state")
                kind = {"downloading": "active", "paused": "paused", "failed": "failed", "queued": "queued"}.get(
                    state, "queued")
                frac = min(1.0, done / total) if total else 0.0
                phase = prog.get("phase")
                if state == "downloading" and phase in ("Merging", "Verifying"):
                    text, frac = ("Merging…" if phase == "Merging" else "Verifying…"), 1.0
                else:
                    text = f"{fmt_size(done)} / {'~' if total else ''}{fmt_size(total)}" if total else fmt_size(done)
                    if frac:
                        text = f"{frac * 100:.0f}%   ·   " + text
                    if state in ("failed", "paused", "queued") and not done:
                        text = {"failed": "Failed", "paused": "Paused", "queued": "Queued"}[state]
                    elif state in ("failed", "paused"):
                        text = f"{state.capitalize()} at {frac * 100:.0f}%   ·   {fmt_size(done)}"
                row.setData(2, PROGRESS_ROLE, (frac, text, kind))
                speed = fmt_speed(prog.get("speed", 0)) if state == "downloading" else ""
                eta = fmt_duration(prog["eta"]) if state == "downloading" and prog.get("eta") else ""
                status = item.get("status", "")
                if state == "downloading" and status == "Downloading":
                    done_p, total_p = prog.get("parts", (0, 0))
                    conn = prog.get("connections") or 0
                    status = f"{conn} conn · {done_p}/{total_p} pieces" if conn else f"{done_p}/{total_p} pieces"
                vals = [name, q, "", speed, eta, status]
                status_col = 5
            else:
                r = item.get("result") or {}
                fin = time.strftime("%d/%m %H:%M", time.localtime(item["finished_at"])) if item.get(
                    "finished_at") else ""
                vals = [name, q, fmt_size(r.get("size", 0)), fmt_duration(r["duration"]) if r.get("duration") else "",
                        fin, str(Path(job["output"]).parent)]
                status_col = None
        for i, v in enumerate(vals):
            if row.text(i) != v:
                row.setText(i, v)
        row.setToolTip(0, vals[0])
        if status_col is not None:
            st = item.get("status", "")
            color = c["danger"] if st.startswith(("Failed", "Error")) else (
                c["success"] if st.startswith("Done") else (c["warn"] if st.startswith(("Paused", "Waiting"))
                                                            else c["text"]))
            row.setForeground(status_col, QColor(color))
            row.setToolTip(status_col, st)
        if page == "finished":
            row.setToolTip(5, vals[5])

    # ------------------------------------------------------------------ periodic
    def _tick(self):
        try:
            self.m.poll()
        except Exception:  # a bug must never stop the app from receiving captures / running downloads
            log.exception("error in the app loop")
            self.status("An internal error happened - it was written to the log (app\\logs). The app keeps running.")
        while True:
            try:
                ev = self.tray.events.get_nowait()
            except Exception:
                break
            if ev == "show":
                self.show_window()
            elif ev == "exit":
                self.show_window()
                self.close()
                return
            elif ev.startswith("act:"):
                try:
                    tray_menu.run(self, ev[4:])
                except Exception:  # noqa: BLE001
                    log.exception("tray menu action %s", ev)
        try:
            self.scrobbler.tick()
        except Exception:   # noqa: BLE001
            log.exception("scrobble tick")
        if self.tray.available and time.time() - self._tray_menu_at > 2:
            self._tray_menu_at = time.time()
            try:
                self.tray.set_menu(tray_menu.build(self))
            except Exception:  # noqa: BLE001
                log.exception("tray menu")
        try:
            self.lib.poll()
            self._library_events()
        except Exception:
            log.exception("error in the library loop")
        if getattr(self, "_pages_old", False) and not self._film_on():
            self.library_changed()
        self._update_header()

    # ------------------------------------------------------------------ library (AniList)
    def _library_events(self):
        if not self.m.server:
            return
        import queue as _q
        import anilist
        while True:
            try:
                ev = self.m.server.events.get_nowait()
            except _q.Empty:
                return
            log.info("event from local server: %s", ev["type"])
            if ev["type"] == "show":  # the user started the app again: show this copy
                self.show_window()
            elif ev["type"] == "anilist-auth":
                token = anilist.token_from_redirect(ev["url"])
                log.info("AniList sign-in link received (token %s)", "found" if token else "MISSING")
                if token:
                    self.show_window()
                    self.show_page("library")
                    self.lib.sign_in_with_token(token)
            elif ev["type"] == "auto-done":
                self.auto.done(ev)
            elif ev["type"] == "netflix-sync-now":
                self.netflix_sync_now()
            elif ev["type"] == "netflix-history":
                msg = self.netflix.merge(ev["report"])
                more = self.lib.netflix_import(*self.netflix.watched())   # -> AniList / Trakt
                self.status(msg + (f" · {more}" if more else ""))
                if hasattr(self, "library_page"):
                    self.library_page.refresh()
            elif ev["type"] == "auto-try":
                msg = self.auto.try_now(ev["pageUrl"], visible=ev.get("visible", False))
                if msg:
                    self.status(msg)
            elif ev["type"] == "visited":  # an aniplus show/episode page was opened: learn its links
                self.lib.note_page(ev["pageUrl"], "")
            elif ev["type"] == "watched":
                msg = self.lib.watched(ev["pageUrl"], ev["pageTitle"], "browser", ev.get("duration") or 0)
                if msg:
                    self.status(msg)
                    self.notify("Anime Tracker", msg, False)

    def _chrome_tick(self):
        srv = self.m.server
        if not srv:
            return
        work = srv.auto_waiting or srv.netflix_waiting or bool(self.auto.jobs) or self.netflix.busy
        try:
            self.chrome.tick(work, srv.extension_seen, srv.user_windows)
        except Exception:  # noqa: BLE001 - never stops the app
            log.exception("Chrome on demand")

    def intro_times(self, path: str, online: list) -> list:
        """AniSkip / IntroDB times merged with the ones found in the file (blocking: a worker thread)."""
        try:
            import intro_detect
            from downloader import find_tool
            local = intro_detect.detect(path, self.intro_store, find_tool("ffmpeg"), find_tool("ffprobe"))
            return intro_detect.merge(online, local)
        except Exception:  # noqa: BLE001 - never stops the player
            log.exception("intro detection")
            return online

    def _intro_after_download(self, item: dict, outcome: str, payload):
        """A finished download: find its opening / ending now (seconds, in the background), ready when played."""
        out = (item.get("job") or {}).get("output") or ""
        if outcome != "done" or not out or not os.path.exists(out):
            return
        threading.Thread(target=lambda: self.intro_times(out, []), daemon=True, name="intro-detect").start()

    def _backup_tick(self):
        """Nightly export of the app's data (backup.py), in the background."""
        import backup
        st = self.m.settings
        if not backup.due(st) or getattr(self, "_backup_busy", False):
            return
        from paths import DATA_DIR
        dest = Path(st.get("backup_dir") or backup.default_dir())
        self._backup_busy = True
        st["backup_last"] = time.time()
        self.m.save_settings()

        try:
            self.lib.write_id_map()     # (the ID table goes into the backup too)
        except Exception:   # noqa: BLE001
            log.exception("id map")

        def work():
            try:
                log.info("backup: %s", backup.make(DATA_DIR, dest))
            except Exception:   # noqa: BLE001
                log.exception("backup")
            finally:
                self._backup_busy = False
        threading.Thread(target=work, daemon=True).start()

    def _netflix_tick(self):
        """Nightly Netflix history sync (settings netflix_sync / netflix_hour)."""
        try:
            hour = int(setting(self.m.settings, "netflix_hour"))
        except (TypeError, ValueError):
            hour = 4
        if setting(self.m.settings, "netflix_sync") and self.netflix.due(hour):
            self.netflix_sync_now(by_hand=False)

    def netflix_review(self):
        import netflix_review
        msg = netflix_review.open_review(self, self.lib)
        if msg:
            self.status(msg)

    def netflix_sync_now(self, by_hand: bool = True) -> str:
        """Ask the browser extension to read every profile's Netflix history (it asks the app every 30 s)."""
        if self.netflix.busy:
            msg = "Netflix sync already running…"
        elif not self.m.server:
            msg = "Netflix sync: the app's local server isn't running"
        else:
            self.m.server.ask_netflix(self.netflix.new_job())
            msg = "Netflix: reading every profile's history in Chrome (a minimized window, about a minute)…"
            log.info("Netflix sync asked for (%s)", "Sync now" if by_hand else "nightly")
        if by_hand:
            self.status(msg)
        return msg

    def _watch_players(self):
        if self._watch_busy:
            return
        self._watch_busy = True

        def done(events, err):
            self._watch_busy = False
            for ev in events or []:
                if ev["type"] == "progress" and ev["path"]:
                    self.lib.local_progress_event(ev["path"], ev["position"], ev["duration"], ev["player"])
                elif ev["type"] == "watched":
                    if ev["path"]:
                        msg = self.lib.local_watched(ev["path"], ev["duration"], ev["player"])
                    else:
                        msg = self.lib.watched("", ev["name"], ev["player"], ev["duration"])
                    if msg:
                        self.status(msg)
                        self.notify("Anime Tracker", msg, False)
            if err is None:
                self.lib.vlc_handled(self.watcher._last_vlc)
        self.lib.run_aside(self.watcher.poll, done)   # (a slow aniplus / Trakt answer must not stop the counting)

    def _film_on(self) -> bool:
        """A video fills the screen: drawing the pages again (up to 0.1 s) would make it stutter."""
        return any(isValid(p) and p.isVisible() and p.is_full() for p in getattr(self, "players", []))

    def library_changed(self):
        if self._film_on():
            self._pages_old = True     # drawn when the film is closed / in a window again (_tick)
            return
        self._pages_old = False
        if hasattr(self, "library_page"):
            self.library_page.refresh()
        if hasattr(self, "home_page"):
            self.home_page.refresh()
        if hasattr(self, "stats_page"):
            self.stats_page.refresh()
        if hasattr(self, "trees"):
            self._update_counts()

    def library_message(self, text: str):
        self.status(text)
        if text.startswith(("Marked", "Watched")):
            self.notify("Anime Tracker", text, False)

    def play_file(self, path: str, media_id: int | None = None, episode: int | None = None,
                  page_url: str = "", page_title: str = "", like: dict | None = None, original: bool = False):
        """Open the built-in player. Near the end the episode is marked watched on AniList."""
        from library import ppath
        path = ppath(path)   # one spelling per file: positions saved from any page are found from any page
        play = path          # the file shown: the episode itself, or its 4K copy
        import upscale
        orig = upscale.original_of(path)
        if orig:             # asked for a 4K copy: watched / resume / next stay on the episode's own file
            path = ppath(str(orig))
        elif not original and self.m.settings.get("play_4k", True):
            try:
                import display_hz
                hz = max(display_hz.rates(None) or [0])   # what the screen can do (the Hz switch gets it there)
            except Exception:   # noqa: BLE001
                hz = 0
            c = upscale.pick_copy(path, hz)
            if c:
                play = str(c)
        try:
            from player import PlayerWindow
        except ImportError:
            os.startfile(path)
            self.status("Built-in player not available - opened in your default player.")
            return
        lib = self.lib

        def watched():
            dur = p.player.duration() / 1000 if isValid(p) else 0
            if media_id and episode:
                msg = lib._mark(media_id, episode, Path(path).stem, source="Video Capture player")
                lib.local_progress.setdefault(path, {}).update(watched=True, pos=dur, dur=dur, updated=time.time())
            elif page_url.startswith("http"):  # a download: its page title says what it is
                msg = lib.watched(page_url, page_title or Path(path).stem, "player", dur)
                lib.local_progress.setdefault(path, {}).update(watched=True, pos=dur, dur=dur, updated=time.time())
            else:  # a file from the library folders
                msg = lib.local_watched(path, dur, "Video Capture player")
            if msg:
                self.status(msg)
            lib.resume.pop(path, None)
            lib.save()

        saved_at = [time.time()]

        def position(pos, dur):
            if time.time() - saved_at[0] > 60:      # a power cut in a film loses a minute, not the whole spot
                saved_at[0] = time.time()
                lib.save()
            if dur and pos > 5:
                lib.local_progress_event(path, pos, dur, "Video Capture player")
                try:
                    self.scrobbler.position(path, pos, dur)
                except Exception:   # noqa: BLE001 - Trakt never stops the player
                    log.exception("scrobble")
            if dur and 30 < pos < dur * 0.95:
                lib.resume[path] = round(pos, 1)
            elif dur and pos >= dur * 0.95:
                lib.resume.pop(path, None)   # (a jump back to the start keeps the old spot until 30 s)

        def next_ep(state=None):
            dl = lib.downloaded(self.m.items).get(media_id, {})
            later = sorted(x for x in dl if x > (episode or 0))
            if later:
                self.play_file(dl[later[0]], media_id, later[0], like=state)
            else:
                self.status("No later episode downloaded - use Watch next in Library to open it on aniplus.")

        title = Path(path).stem
        if media_id:
            from anilist import title_of
            m = (lib.entries.get(media_id) or {}).get("media") or {}
            title = f"{title_of(m)} - episode {episode}" if m else title
        def segments(duration):
            """Intro / recap / credits times: AniSkip for anime (MyAnimeList id), IntroDB for TV (IMDb id), together
            with what this PC finds in the file itself (intro_detect: the opening's real place in THIS file)."""
            import intros
            online = []
            if media_id and episode:
                mal = ((lib.entries.get(media_id) or {}).get("media") or {}).get("idMal")
                online = intros.anime(mal, episode, duration) if mal else []
            else:
                parsed = naming.parse_title(page_title or Path(path).stem, page_url or "")
                imdb = lib.imdb_for(parsed["series"], parsed["season"]) if parsed["series"] else None
                online = intros.tv(imdb, parsed["season"], parsed["episode"]) if imdb else []
            return self.intro_times(path, online)

        if not media_id:  # a file on this PC: the next episode file next to it, if any
            from player_memory import next_episode_file
            nxt = next_episode_file(Path(path))
            next_ep = (lambda state=None: self.play_file(str(nxt), like=state)) if nxt else None
        prog = lib.progress_of(path)   # built-in player or VLC & co., whichever stopped later
        start = 0.0 if prog.get("watched") else float(prog.get("pos") or 0)
        if play != path:
            title += " · " + Path(play).stem.rsplit("[", 1)[-1].rstrip("]")
        p = PlayerWindow(play, title, self.colors, start if start > 30 else 0.0, on_watched=watched,
                         on_position=position, on_next=next_ep, source=path,
                         settings=self.m.settings, save_settings=self.m.save_settings, segments_loader=segments)
        self.players = [x for x in self.players if isValid(x)] + [p]
        p.destroyed.connect(lambda *_: lib.save())
        p.take_state(like)   # the next episode: in the same place / full screen as the one before

    def _update_header(self):
        o = self.m.overall()
        s = self.m.settings
        bits = []
        if o["running"]:
            bits.append(f"{o['running']} downloading · {o['percent']:.0f}%"
                        + (f" · {fmt_speed(o['speed'])}" if o["speed"] else ""))
        else:
            c = self.m.counts()
            bits.append(f"{c['captured']} captured · {c['downloads']} in downloads · {c['finished']} finished")
        if setting(s, "speed_limit_mbps"):
            bits.append(f"limit {setting(s, 'speed_limit_mbps'):g} MB/s")
        if setting(s, "schedule_enabled"):
            bits.append(f"schedule {setting(s, 'schedule_from')}–{setting(s, 'schedule_to')}"
                        + ("" if in_schedule(s) else " (waiting)"))
        self.subtitle.setText("   ·   ".join(bits))
        listening = self.m.server is not None
        self.conn.setText(("●  Ready - listening for the browser extension" if listening else
                           "●  Port busy - is Video Capture already running?"))
        self.conn.setStyleSheet(f"color: {self.colors['success'] if listening else self.colors['danger']};")
        if o["running"]:
            self.tray.set_tooltip(f"Video Capture - {o['running']} downloading, {o['percent']:.0f}%")

    def _update_counts(self):
        c = self.m.counts()
        c["library"] = len(self.lib.unmatched)  # shows waiting to be matched
        for k, b in self.nav.items():
            b.set_count(c.get(k, 0))
        for k in PAGES:
            self._update_empty(k)

    def _update_empty(self, key: str):
        st = self.page_stacks[key]
        st.setCurrentIndex(0 if self.trees[key].topLevelItemCount() else 1)

    # ------------------------------------------------------------------ selection & actions
    def selected(self) -> list[dict]:
        if self.page not in self.trees:
            return []
        tree = self.trees[self.page]
        ids = []
        for row in tree.selectedItems():
            if row.data(0, ID_ROLE):
                ids.append(row.data(0, ID_ROLE))
            else:  # a group header selects the whole group
                ids += [row.child(i).data(0, ID_ROLE) for i in range(row.childCount())]
        seen, out = set(), []
        for i in ids:
            it = self.m.find(i)
            if it and i not in seen:
                seen.add(i)
                out.append(it)
        return out

    def _update_actions(self):
        sel = self.selected()
        for key, b in getattr(self, "action_buttons", {}).items():
            b.setEnabled(key == "clear" or bool(sel))

    def _double_click(self, page: str):
        {"captured": lambda: self.do_action("download"), "downloads": lambda: self.do_action("details"),
         "finished": lambda: self.do_action("folder")}[page]()  # never auto-play: no surprise sound

    def _context_menu(self, page: str, pos):
        if not self.selected():
            return
        menu = QMenu(self)
        for key in ACTIONS[page]:
            if key == "clear":
                continue
            label, ic, _ = ACTION_INFO[key]
            a = QAction(theme.icon(ic, self.colors["danger"] if key == "remove" else self.colors["text"], 16),
                        label, menu)
            a.triggered.connect(lambda _=False, k=key: self.do_action(k))
            menu.addAction(a)
        if page == "finished":
            import upscale_menu
            outs = [it["job"]["output"] for it in self.selected() if it.get("job") and it["job"].get("output")
                    and Path(it["job"]["output"]).exists()]
            upscale_menu.add_actions(menu, self, outs, self)
        menu.exec(self.trees[page].viewport().mapToGlobal(pos))

    def do_action(self, key: str):
        sel = self.selected()
        if key == "download":
            if not sel:
                return
            item = sel[0]
            if (item.get("info") or {}).get("role") in (None, "error"):
                QMessageBox.information(self, "Not ready", "This stream could not be read. Try Re-check, or play the "
                                                           "video again in the browser to capture a fresh link.")
                return
            if item["id"] not in self.m.active:
                self.ask_download(item, self.m.already_downloaded(item))
        elif key == "copy" and sel:
            QApplication.clipboard().setText("\n".join(x["url"] for x in sel))
            self.status(f"Copied {len(sel)} address(es)")
        elif key == "recheck":
            self.m.recheck(sel)
        elif key == "details" and sel:
            DetailsDialog(self, sel[0], self.m.group(sel[0])).show()
        elif key == "pause":
            self.m.stop(sel)
        elif key == "resume":
            self.m.resume(sel)
        elif key == "play" and sel and sel[0].get("job"):
            it = sel[0]
            out = it["job"]["output"]
            if not Path(out).exists():
                QMessageBox.information(self, "Missing", "The file is no longer there.")
                return
            p = naming.parse_title(it.get("pageTitle") or "", it.get("pageUrl") or "")
            from library import show_key
            mid = self.lib.map.get(show_key(p["series"], p["season"])) if p["series"] else None
            self.play_file(out, mid, p["episode"] if mid else None, it.get("pageUrl", ""), it.get("pageTitle", ""))
        elif key == "folder" and sel and sel[0].get("job"):
            out = Path(sel[0]["job"]["output"])
            if out.exists():
                subprocess.Popen(["explorer", "/select,", str(out)])
            elif out.parent.exists():
                os.startfile(out.parent)
        elif key in ("remove", "clear"):
            items = sel if key == "remove" else [x for x in self.m.items if self.m.tab_for(x) == self.page]
            items = [x for x in items if x["id"] not in self.m.active]
            if not items:
                if key == "remove" and sel:
                    QMessageBox.information(self, "Downloading", "Pause the running download first.")
                return
            choice = confirm_remove(self, len(items), self.m.leftover_bytes(items), self.page == "finished")
            if choice:
                n = self.m.remove(items, delete_pieces=(choice == "delete"))
                self.status(f"Removed {n} item(s)" + (" and their downloaded pieces" if choice == "delete" else ""))

    def _queue(self, item: dict, job: dict):
        if not self.m.queue_download(item, job):
            QMessageBox.information(self, "Already downloading", "This video is downloading right now.")
        elif self.page == "captured":
            self.status(f"Downloading {Path(job['output']).name} - see the Downloads page")

    def open_settings(self, tab: str = ""):
        def saved():
            self.m.save_settings()
            self.apply_theme()
            for item in self.m.items:
                if not item.get("hidden"):
                    self.item_changed(item)
        SettingsDialog(self, self.m.settings, saved, tab).exec()
        if hasattr(self, "library_page"):
            self.library_page.refresh()

    # ------------------------------------------------------------------ window / tray
    def changeEvent(self, event):
        if event.type() == QEvent.WindowStateChange and self.isMinimized() and \
                setting(self.m.settings, "minimize_to_tray") and self.tray.available:
            QTimer.singleShot(0, self.hide)
            if not self.m.settings.get("tray_hint_shown"):
                self.m.settings["tray_hint_shown"] = True
                self.m.save_settings()
                self.tray.notify("Video Capture is still running", "It keeps downloading. Click the tray icon to "
                                                                   "open it.")
        super().changeEvent(event)

    @staticmethod
    def _tray_icon_file() -> str:
        """The app's own symbol as an .ico for the tray icon and its notifications."""
        try:
            from paths import DATA_DIR
            path = DATA_DIR / "cache" / "tray_icon.ico"
            path.parent.mkdir(parents=True, exist_ok=True)
            if theme.save_app_ico(path):
                return str(path)
        except Exception:  # noqa: BLE001
            log.exception("tray icon")
        return ""

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self.m.active and QMessageBox.question(
                self, "Downloads running", "Downloads are in progress. Stop them and exit?\n"
                                           "Downloaded pieces are kept - press Resume next time.") != QMessageBox.Yes:
            event.ignore()
            return
        self.timer.stop()
        for p in self.players:
            if isValid(p):
                p.close()
        self.lib.save()
        self.phone.stop()
        import upscale
        if upscale._jobs is not None:      # a 4K file being made goes on next time
            upscale._jobs.shutdown()
        self.m.close()
        self.tray.close()
        event.accept()
