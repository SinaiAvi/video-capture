"""Show page (like the AniList phone app): banner, cover, info, seasons & movies, episodes, wallpapers.

Opened from the Library ("Show page", right-click, or Ctrl+I) for the selected show. Everything comes from
AniList (public data, no sign-in needed) and the user's list; wallpapers from wallhaven.cc (wallpapers.py).
Network work runs on threads; results come back through a Qt signal. Pictures are cached on disk.
"""

import hashlib
import html
import http.client
import json
import os
import re
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import anilist
import theme
import wallpapers
from anilist import STATUS_LABEL, title_of

DETAIL_QUERY = """query ($id: Int) { Media(id: $id, type: ANIME) { id idMal title { romaji english native }
  format status episodes duration season seasonYear averageScore popularity genres
  startDate { year month day } description(asHtml: false) bannerImage coverImage { extraLarge large color }
  studios(isMain: true) { nodes { name } } trailer { id site } nextAiringEpisode { episode airingAt }
  streamingEpisodes { title thumbnail }
  characters(perPage: 12, sort: [ROLE, RELEVANCE]) { edges { role node { name { full } image { medium } }
    voiceActors(language: JAPANESE) { name { full } } } } } }"""
DETAIL_DAYS = 1
UA = "VideoCapture/1.3 (Anime Tracker; Windows)"


def auto_4k_of(settings: dict, mid) -> str:
    """The 4K copy made by itself for this show's downloads ("" = none)."""
    return (settings.get("auto_4k") or {}).get(str(mid), "") if mid else ""


class _Bus(QObject):
    """Thread -> UI: emit(callback, value) runs callback(value) on the UI thread."""
    call = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._run)

    @staticmethod
    def _run(fn, v):
        try:
            fn(v)
        except RuntimeError as e:   # the window it was for was closed meanwhile (picture arrived late)
            if "already deleted" not in str(e):
                raise


class Images:
    """Download-once picture cache: get(url, size_hint, callback(QPixmap))."""

    def __init__(self, folder: Path, bus: _Bus):
        self.folder, self.bus = folder, bus
        self._waiting: dict[str, list] = {}         # url -> who waits for it (each picture is fetched once)
        self._gate = threading.Semaphore(8)
        folder.mkdir(parents=True, exist_ok=True)

    def path(self, url: str) -> Path:
        ext = re.search(r"\.(jpe?g|png|webp|gif)(?:\?|$)", url or "", re.I)
        return self.folder / (hashlib.sha1(url.encode()).hexdigest() + ("." + ext.group(1) if ext else ".img"))

    def get(self, url: str, done):
        if not url:
            return
        p = self.path(url)
        if p.exists() and p.stat().st_size:
            pm = QPixmap(str(p))
            if not pm.isNull():
                done(pm)
                return

        if url in self._waiting:
            self._waiting[url].append(done)
            return
        self._waiting[url] = [done]

        def ready(ok):
            pm = QPixmap(str(p)) if ok else None
            for fn in self._waiting.pop(url, []):
                if pm is None or pm.isNull():
                    continue
                try:
                    fn(pm)
                except RuntimeError:      # its card is gone (the page was drawn again meanwhile)
                    pass

        def work():
            ok = False
            try:
                with self._gate:
                    req = urllib.request.Request(url, headers={"User-Agent": UA})
                    with urllib.request.urlopen(req, timeout=30) as r:
                        data = r.read()
                tmp = p.with_name(p.name + ".part")
                tmp.write_bytes(data)
                os.replace(tmp, p)
                ok = True
            except (OSError, ValueError, http.client.HTTPException):
                pass
            self.bus.call.emit(ready, ok)
        threading.Thread(target=work, daemon=True).start()


def run(bus: _Bus, work, done):
    """work() on a thread; done(result, error) on the UI thread."""
    def go():
        try:
            res, err = work(), None
        except Exception as e:  # shown to the user, never crashes the window
            res, err = None, e
        bus.call.emit(lambda v: done(*v), (res, err))
    threading.Thread(target=go, daemon=True).start()


def clean_description(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def episode_titles(streaming: list[dict]) -> dict[int, dict]:
    """AniList's streaming list ("Episode 3 - Title") -> {3: {"title", "thumb"}}."""
    out = {}
    for s in streaming or []:
        m = re.match(r"\s*(?:Episode|Ep\.?)\s*(\d+)\s*[-:–]\s*(.*)", s.get("title") or "", re.I)
        if m:
            out[int(m.group(1))] = {"title": m.group(2).strip(), "thumb": s.get("thumbnail")}
    return out


def _airing_text(sec: float) -> str:
    if sec < 3600:
        return f"{max(1, int(sec // 60))} min"
    if sec < 86400:
        return f"{int(sec // 3600)} h"
    return f"{int(sec // 86400)} days"


class Banner(QWidget):
    """The banner picture, cropped to fill, darkened towards the bottom so text on it stays readable."""

    def __init__(self, colors: dict):
        super().__init__()
        self.colors = colors
        self.pix = None
        self.tint = QColor(colors["surface2"])
        self.setMinimumHeight(250)

    def set_pixmap(self, pm: QPixmap):
        self.pix = pm if pm and not pm.isNull() else None
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = self.rect()
        path = QPainterPath()
        path.addRoundedRect(QRectF(r), 14, 14)
        p.setClipPath(path)
        p.fillRect(r, self.tint)
        if self.pix:
            pm = self.pix.scaled(r.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            p.drawPixmap(QPoint((r.width() - pm.width()) // 2, (r.height() - pm.height()) // 3), pm)
        g = QLinearGradient(0, 0, 0, r.height())
        g.setColorAt(0.0, QColor(0, 0, 0, 20))
        g.setColorAt(0.55, QColor(0, 0, 0, 120))
        g.setColorAt(1.0, QColor(0, 0, 0, 215))
        p.fillRect(r, g)


class ShowWindow(QWidget):
    """window: the MainWindow (gives .lib, .m, .colors, .play_file(), .status(), .library_page)."""

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._compact(self.height() < 640)

    def _compact(self, on: bool):
        """A low window: smaller banner and cover, so the episode list keeps most of the room."""
        if getattr(self, "_is_compact", None) == on or not hasattr(self, "banner"):
            return
        self._is_compact = on
        self.banner.setMinimumHeight(108 if on else 250)
        self.cover.setFixedSize(*((64, 90) if on else (150, 212)))
        self.layout().setContentsMargins(*((10, 8, 10, 8) if on else (18, 16, 18, 16)))
        self.layout().setSpacing(6 if on else 12)
        self.title.setStyleSheet("color: white; font-size: %dpx; font-weight: 700; background: transparent;"
                                 % (19 if on else 26))
        lay = self.banner.layout()
        lay.setContentsMargins(*((14, 10, 14, 10) if on else (22, 22, 22, 18)))

    def __init__(self, window, media_id: int):
        super().__init__(None, Qt.Window)
        self.w, self.lib, self.c = window, window.lib, window.colors
        self.setAttribute(Qt.WA_DeleteOnClose)
        c = self.c
        self.setStyleSheet(theme.stylesheet(c) + f"""
            QFrame#card {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px; }}
            QPushButton#chip {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 14px;
                                padding: 4px 14px; }}
            QPushButton#chip:checked {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; }}
            QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; border-radius: 8px;
                                   padding: 6px 14px; font-weight: 600; }}
            QPushButton#primary:disabled {{ background: {c['surface2']}; color: {c['muted']};
                                            border: 1px solid {c['border']}; }}
        """)
        self._blank = QPixmap(128, 72)
        self._blank.fill(QColor(c["surface2"]))
        self.resize(1180, 860)
        self.bus = _Bus()
        cache = Path(self.lib.data_dir) / "cache"
        self.images = Images(cache / "img", self.bus)
        self.detail_dir = cache / "media"
        self.detail_dir.mkdir(parents=True, exist_ok=True)
        self.details: dict[int, dict] = {}
        self.history: list[int] = []
        self.mid = None
        self.season_mid = None
        self.walls: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # ---- banner with cover, title, facts, buttons
        self.banner = Banner(self.c)
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(22, 22, 22, 18)
        bl.setSpacing(20)
        self.cover = QLabel()
        self.cover.setFixedSize(150, 212)
        self.cover.setScaledContents(True)   # smaller in a low window (_compact)
        self.cover.setStyleSheet("border-radius: 10px; background: rgba(255,255,255,0.08);")
        bl.addWidget(self.cover, 0, Qt.AlignBottom)
        col = QVBoxLayout()
        col.addStretch()
        self.back_btn = QPushButton("‹ Back")
        self.back_btn.setObjectName("chip")
        self.back_btn.clicked.connect(self.go_back)
        self.back_btn.hide()
        col.addWidget(self.back_btn, 0, Qt.AlignLeft)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setStyleSheet("color: white; font-size: 26px; font-weight: 700; background: transparent;")
        col.addWidget(self.title)
        self.subtitle = QLabel()
        self.subtitle.setStyleSheet("color: rgba(255,255,255,0.80); font-size: 13px; background: transparent;")
        col.addWidget(self.subtitle)
        self.facts = QLabel()
        self.facts.setWordWrap(True)
        self.facts.setStyleSheet("color: rgba(255,255,255,0.92); font-size: 13px; background: transparent;")
        col.addWidget(self.facts)
        from flow_layout import FlowLayout
        btns_w = QWidget()
        btns_w.setAttribute(Qt.WA_TranslucentBackground, True)
        # see-through buttons over the banner - but "Watch next" (no border) needs its own color to be seen
        btns_w.setStyleSheet(f"""
            QWidget {{ background: transparent; }}
            QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; }}
            QPushButton#primary:hover {{ background: {c['accent_hover']}; }}
            QPushButton#primary:disabled {{ background: {c['surface2']}; color: {c['muted']};
                                            border: 1px solid {c['border']}; }}
        """)
        btns = FlowLayout(btns_w, spacing=8)     # wraps in a narrow window
        self.watch_btn = QPushButton("Watch next")
        self.watch_btn.setObjectName("primary")
        self.watch_btn.clicked.connect(self.watch_next)
        self.play_btn = QPushButton("Play downloaded")
        self.play_btn.clicked.connect(self.play_downloaded)
        self.add_btn = QPushButton("Add to list")
        self.add_btn.clicked.connect(self.add_to_list)
        self.status_btn = QPushButton()
        self.status_btn.clicked.connect(self.status_menu)
        self.auto_btn = QPushButton()
        self.auto_btn.setCheckable(True)
        self.auto_btn.setToolTip("Download the next episodes of this show by itself (inside the download schedule, "
                                 "e.g. at night): it opens the episode in Chrome, tries the free servers and "
                                 "downloads the best one.")
        self.auto_btn.clicked.connect(self._auto_clicked)
        self.a4k_btn = QPushButton()
        self.a4k_btn.setToolTip("Make a 4K copy of every episode of this show that downloads (Fast, Best or "
                                "smooth), and of the ones already here that you haven't watched.")
        self.a4k_btn.clicked.connect(self.auto_4k_menu)
        self.trailer_btn = QPushButton("Trailer")
        self.trailer_btn.clicked.connect(self.open_trailer)
        self.where_btn = QPushButton("Where to watch")
        self.where_btn.setToolTip("This PC, aniplus, Netflix (when someone at home watched it there)")
        self.where_btn.clicked.connect(lambda: __import__("where").menu(self, self.mid))
        self.anilist_btn = QPushButton("AniList")
        self.anilist_btn.clicked.connect(lambda: webbrowser.open(f"https://anilist.co/anime/{self.mid}"))
        for b in (self.watch_btn, self.play_btn, self.add_btn, self.status_btn, self.auto_btn, self.a4k_btn,
                  self.trailer_btn, self.where_btn, self.anilist_btn):
            b.setCursor(Qt.PointingHandCursor)
            btns.addWidget(b)
        col.addWidget(btns_w)
        bl.addLayout(col, 1)
        root.addWidget(self.banner)
        self._is_compact = None

        # ---- tabs
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.seasons = QListWidget()
        self.seasons.setSpacing(4)
        self.seasons.setSelectionMode(QAbstractItemView.SingleSelection)
        self.seasons.currentRowChanged.connect(self._season_selected)
        self.seasons.itemDoubleClicked.connect(lambda it: self.open(it.data(Qt.UserRole)))
        self.tabs.addTab(self.seasons, "Seasons && movies")

        self.episodes = QTreeWidget()
        self.episodes.setHeaderLabels(["#", "Episode", "Watched", "On this PC", ""])
        self.episodes.setRootIsDecorated(False)
        self.episodes.setIconSize(QSize(128, 72))
        self.episodes.setUniformRowHeights(True)
        self.episodes.itemDoubleClicked.connect(self._episode_activated)
        self.episodes.setContextMenuPolicy(Qt.CustomContextMenu)
        self.episodes.customContextMenuRequested.connect(self._episode_menu)
        ep_box = QWidget()
        el = QVBoxLayout(ep_box)
        el.setContentsMargins(0, 8, 0, 0)
        self.ep_head = QLabel()
        self.ep_head.setObjectName("muted")
        el.addWidget(self.ep_head)
        el.addWidget(self.episodes, 1)
        self.tabs.addTab(ep_box, "Episodes")

        about = QScrollArea()
        about.setWidgetResizable(True)
        about.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        self.about_layout = QVBoxLayout(inner)
        self.about_text = QLabel()
        self.about_text.setWordWrap(True)
        self.about_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.about_layout.addWidget(self.about_text)
        self.cast = QGridLayout()
        self.cast.setSpacing(12)
        self.about_layout.addLayout(self.cast)
        self.about_layout.addStretch()
        about.setWidget(inner)
        self.tabs.addTab(about, "About")

        self.tabs.addTab(self._build_wallpapers(), "Wallpapers")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.open(media_id, remember=False)

    # ------------------------------------------------------------------ loading
    def open(self, media_id, remember: bool = True):
        if not media_id:
            return
        if remember and self.mid and self.mid != media_id:
            self.history.append(self.mid)
        self.back_btn.setVisible(bool(self.history))
        self.mid = int(media_id)
        self.season_mid = self.mid
        self.walls = []
        self.wall_list.clear()
        m = self.lib.media_for(self.mid)
        self.title.setText(title_of(m) or f"#{self.mid}")
        self.setWindowTitle(title_of(m) or "Show")
        self._fill_basic()
        self._fill_seasons()
        cached = self._cached_detail(self.mid)
        if cached:
            self._got_detail(self.mid, cached)
        if not cached or time.time() - cached.get("_fetched", 0) > DETAIL_DAYS * 86400:
            mid = self.mid
            run(self.bus, lambda: anilist.AniList(None).query(DETAIL_QUERY, {"id": mid}, auth=False)["Media"],
                lambda res, err: self._fetched(mid, res, err))

    def go_back(self):
        if self.history:
            mid = self.history.pop()
            self.open(mid, remember=False)
            self.back_btn.setVisible(bool(self.history))

    def _cached_detail(self, mid: int) -> dict | None:
        if mid in self.details:
            return self.details[mid]
        p = self.detail_dir / f"{mid}.json"
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        self.details[mid] = d
        return d

    def _fetched(self, mid: int, res, err):
        if err or not res:
            if mid == self.mid and not self.details.get(mid):
                self.facts.setText(f"Couldn't load the details from AniList ({err}).")
            return
        res["_fetched"] = time.time()
        self.details[mid] = res
        try:
            (self.detail_dir / f"{mid}.json").write_text(json.dumps(res), encoding="utf-8")
        except OSError:
            pass
        if mid == self.mid:
            self._got_detail(mid, res)
        elif mid == self.season_mid:
            self._fill_episodes()

    def _got_detail(self, mid: int, d: dict):
        cover = (d.get("coverImage") or {})
        if cover.get("color"):
            self.banner.tint = QColor(cover["color"]).darker(260)
        self.images.get(d.get("bannerImage") or cover.get("extraLarge"), self._set_banner(mid))
        self.images.get(cover.get("extraLarge") or cover.get("large"), self._set_cover(mid))
        t = d.get("title") or {}
        self.title.setText(t.get("english") or t.get("romaji") or self.title.text())
        self.subtitle.setText(" · ".join(x for x in (t.get("romaji"), t.get("native")) if x and x != self.title.text()))
        self._fill_basic(d)
        self._fill_about(d)
        if self.season_mid == mid:
            self._fill_episodes()

    def _set_banner(self, mid):
        return lambda pm: self.banner.set_pixmap(pm) if mid == self.mid else None

    def _set_cover(self, mid):
        def done(pm):
            if mid != self.mid or pm.isNull():
                return
            self.cover.setPixmap(_rounded(pm.scaled(self.cover.size(), Qt.KeepAspectRatioByExpanding,
                                                    Qt.SmoothTransformation), self.cover.size(), 10))
        return done

    # ------------------------------------------------------------------ header
    def _fill_basic(self, d: dict | None = None):
        m = self.lib.media_for(self.mid)
        d = d or {}
        bits = []
        fmt = d.get("format") or m.get("format")
        if fmt:
            bits.append({"TV": "TV", "TV_SHORT": "TV short", "MOVIE": "Movie", "OVA": "OVA", "ONA": "ONA",
                         "SPECIAL": "Special"}.get(fmt, fmt.title()))
        year = d.get("seasonYear") or (d.get("startDate") or {}).get("year") or m.get("seasonYear")
        if d.get("season") and year:
            bits.append(f"{d['season'].title()} {year}")
        elif year:
            bits.append(str(year))
        eps = d.get("episodes") or m.get("episodes")
        if eps:
            bits.append(f"{eps} episodes" + (f" × {d['duration']} min" if d.get("duration") else ""))
        studios = [s["name"] for s in ((d.get("studios") or {}).get("nodes") or [])]
        if studios:
            bits.append(", ".join(studios))
        if d.get("averageScore"):
            bits.append(f"★ {d['averageScore']}%")
        line2 = " · ".join(d.get("genres") or [])
        nxt = d.get("nextAiringEpisode") or m.get("nextAiringEpisode")
        if nxt and nxt.get("airingAt"):
            line2 += ("  ·  " if line2 else "") + \
                f"Episode {nxt['episode']} in {_airing_text(max(0, nxt['airingAt'] - time.time()))}"
        self.facts.setText(" · ".join(bits) + ("<br>" + line2 if line2 else ""))
        e = self.lib.entries.get(self.mid)
        on = e is not None and e.get("status")
        self.add_btn.setVisible(not on)
        self.status_btn.setVisible(bool(on))
        if on:
            total = (e.get("media") or {}).get("episodes")
            self.status_btn.setText(f"{STATUS_LABEL.get(e['status'], e['status'])} · "
                                    f"{e.get('progress') or 0}/{total or '?'}  ▾")
        self.play_btn.setVisible(bool(self._downloaded(self.mid)))
        auto = self.mid in self.lib.auto_shows
        self.auto_btn.setVisible(bool(on))
        self.auto_btn.setChecked(auto)
        self.auto_btn.setText("⬇ Auto-download: on" if auto else "⬇ Auto-download")
        eng = auto_4k_of(self.w.m.settings, self.mid)
        self.a4k_btn.setVisible(bool(on) or bool(self._downloaded(self.mid)))
        self.a4k_btn.setText("✨ Auto " + self._copy_name(eng) if eng else "✨ Auto 4K")
        self.trailer_btn.setVisible(bool((d.get("trailer") or {}).get("site") == "youtube"))

    def status_menu(self):
        menu = QMenu(self)
        for st, label in STATUS_LABEL.items():
            menu.addAction(label, lambda s=st: self._set_status(s))
        menu.addSeparator()
        menu.addAction("Remove from list…", self._remove)
        menu.exec(self.status_btn.mapToGlobal(QPoint(0, self.status_btn.height())))

    def _set_status(self, status: str):
        e = self.lib.entries.get(self.mid) or {}
        self.lib.set_progress(self.mid, e.get("progress") or 0, status, self.lib.media_for(self.mid))
        self.refresh()

    def _remove(self):
        name = title_of(self.lib.media_for(self.mid))
        if QMessageBox.question(self, "Remove from list", f"Remove {name} from your list?\n"
                                "It is also removed on AniList.") == QMessageBox.Yes:
            self.lib.remove(self.mid)
            self.refresh()

    def add_to_list(self):
        self.lib.set_progress(self.mid, 0, "PLANNING", self.lib.media_for(self.mid))
        self.refresh()

    def refresh(self):
        """The list changed (here or elsewhere): update what depends on it."""
        if self.mid is None:
            return
        self._fill_basic(self.details.get(self.mid))
        self._fill_seasons()
        self._fill_episodes()

    def watch_next(self):
        page = getattr(self.w, "library_page", None)
        if self.mid not in self.lib.entries:
            self.add_to_list()
        if page is not None:
            page.set_filter("ALL")
            page.select_media(self.mid)
            page.do("next")

    def _downloaded(self, mid: int) -> dict:
        try:
            return self.lib.downloaded(self.w.m.items).get(mid, {})
        except Exception:
            return {}

    def play_downloaded(self):
        dl = self._downloaded(self.mid)
        if not dl:
            return
        prog = (self.lib.entries.get(self.mid) or {}).get("progress") or 0
        later = [e for e in sorted(dl) if e > prog]
        ep = later[0] if later else max(dl)
        self.w.play_file(dl[ep], self.mid, ep)

    def open_trailer(self):
        t = (self.details.get(self.mid) or {}).get("trailer") or {}
        if t.get("site") == "youtube":
            webbrowser.open(f"https://www.youtube.com/watch?v={t['id']}")

    # ------------------------------------------------------------------ seasons & movies
    def _franchise_rows(self) -> list[dict]:
        g = next((g for g in self.lib.groups() if any(i["id"] == self.mid for i in g["items"] + g["missing"]
                                                      + g.get("movies", []))), None)
        if not g:
            m = self.lib.media_for(self.mid)
            return [{"id": self.mid, "label": "TV series", "title": m.get("title") or {}, "episodes": m.get("episodes"),
                     "status": m.get("status"), "order": (0,), "format": m.get("format")}]
        return sorted(g["items"] + g["missing"] + g.get("movies", []), key=lambda i: i["order"])

    def _fill_seasons(self):
        self.seasons.blockSignals(True)
        self.seasons.clear()
        current = 0
        for k, it in enumerate(self._franchise_rows()):
            row = QListWidgetItem()
            row.setData(Qt.UserRole, it["id"])
            card = self._season_card(it)
            row.setSizeHint(card.sizeHint())
            self.seasons.addItem(row)
            self.seasons.setItemWidget(row, card)
            if it["id"] == self.mid:
                current = k
        self.seasons.setCurrentRow(current)
        self.seasons.blockSignals(False)

    def _season_card(self, it: dict) -> QWidget:
        w = QFrame()
        w.setObjectName("card")
        h = QHBoxLayout(w)
        h.setContentsMargins(10, 8, 12, 8)
        h.setSpacing(14)
        pic = QLabel()
        pic.setFixedSize(54, 76)
        pic.setStyleSheet("border-radius: 6px; background: rgba(127,127,127,0.15);")
        h.addWidget(pic)
        det = self._cached_detail(it["id"])
        url = ((det or {}).get("coverImage") or {}).get("large") or \
            (self.lib.franchise.get(str(it["id"])) or {}).get("cover")
        if url:
            self.images.get(url, lambda pm, p=pic: p.setPixmap(_rounded(
                pm.scaled(p.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation), p.size(), 6))
                if not pm.isNull() else None)
        col = QVBoxLayout()
        col.setSpacing(3)
        name = (it.get("title") or {}).get("english") or (it.get("title") or {}).get("romaji") or ""
        head = QLabel(f"<b>{html.escape(it['label'])}</b>  <span style='color:{self.c['muted']}'>"
                      f"{html.escape(name)}</span>")
        col.addWidget(head)
        e = self.lib.entries.get(it["id"])
        total = it.get("episodes") or ((e or {}).get("media") or {}).get("episodes")
        if e and e.get("status"):
            bar = QProgressBar()
            bar.setFixedHeight(6)
            bar.setTextVisible(False)
            bar.setRange(0, total or max(1, e.get("progress") or 0))
            bar.setValue(e.get("progress") or 0)
            col.addWidget(bar)
            st = f"{STATUS_LABEL.get(e['status'], e['status'])} · {e.get('progress') or 0}/{total or '?'}"
        else:
            st = {"NOT_YET_RELEASED": "Not out yet", "RELEASING": "Airing now"}.get(it.get("status") or "",
                                                                                 "Not on your list")
            if total:
                st += f" · {total} episodes"
        sub = QLabel(st)
        sub.setObjectName("muted")
        col.addWidget(sub)
        h.addLayout(col, 1)
        if not e or not e.get("status"):
            add = QPushButton("Add")
            add.setCursor(Qt.PointingHandCursor)
            add.clicked.connect(lambda _=False, i=it["id"]: (self.lib.set_progress(
                i, 0, "PLANNING", self.lib.media_for(i)), self.refresh()))
            h.addWidget(add)
        go = QPushButton("Open")
        go.setCursor(Qt.PointingHandCursor)
        go.clicked.connect(lambda _=False, i=it["id"]: self.open(i))
        h.addWidget(go)
        if it["id"] == self.mid:
            w.setStyleSheet(f"QFrame#card {{ border: 1px solid {self.c['accent']}; }}")
        return w

    def _season_selected(self, row: int):
        it = self.seasons.item(row)
        if it is None:
            return
        self.season_mid = it.data(Qt.UserRole)
        if self.season_mid not in self.details and not self._cached_detail(self.season_mid):
            mid = self.season_mid
            run(self.bus, lambda: anilist.AniList(None).query(DETAIL_QUERY, {"id": mid}, auth=False)["Media"],
                lambda res, err: self._fetched(mid, res, err))
        self._fill_episodes()

    # ------------------------------------------------------------------ episodes
    def _fill_episodes(self):
        mid = self.season_mid or self.mid
        self.episodes.clear()
        if mid is None:
            return
        d = self._cached_detail(mid) or {}
        m = self.lib.media_for(mid)
        e = self.lib.entries.get(mid) or {}
        total = d.get("episodes") or m.get("episodes")
        nxt = d.get("nextAiringEpisode") or m.get("nextAiringEpisode")
        aired = (nxt["episode"] - 1) if nxt and nxt.get("episode") else total
        count = total or aired or max([e.get("progress") or 0] + list(self._downloaded(mid))) or 0
        titles = episode_titles(d.get("streamingEpisodes"))
        progress = e.get("progress") or 0
        dl = self._downloaded(mid)
        self.ep_head.setText(f"{title_of(m)} — {count or '?'} episodes"
                             + (f", {aired} out" if aired and total and aired < total else "")
                             + ". Double-click: play the downloaded file, or open it on aniplus. "
                               "Right-click: mark watched up to there.")
        for n in range(1, count + 1):
            info = titles.get(n, {})
            out = aired is None or n <= aired
            row = QTreeWidgetItem([str(n), info.get("title") or f"Episode {n}",
                                   "✓" if n <= progress else ("Next" if n == progress + 1 and out else ""),
                                   "⬇ Downloaded" if n in dl else "", "" if out else "Not out yet"])
            row.setData(0, Qt.UserRole, n)
            if n <= progress:
                row.setForeground(2, QColor(self.c["success"]))
            if not out:
                for k in range(5):
                    row.setForeground(k, QColor(self.c["muted"]))
            self.episodes.addTopLevelItem(row)
            row.setIcon(1, self._blank)   # same width for every title, picture or not
            if info.get("thumb"):
                self.images.get(info["thumb"], lambda pm, r=row: r.setIcon(1, pm.scaled(
                    128, 72, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)) if not pm.isNull() else None)
        for k, wdt in enumerate((50, 520, 80, 120, 120)):
            self.episodes.setColumnWidth(k, wdt)
        from PySide6.QtWidgets import QHeaderView
        hdr = self.episodes.header()      # the title column takes the room the window has - no side scrolling
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)

    def _episode_activated(self, row, _col=0):
        mid, n = self.season_mid or self.mid, row.data(0, Qt.UserRole)
        dl = self._downloaded(mid)
        if n in dl:
            self.w.play_file(dl[n], mid, n)
            return
        why = self.lib.not_out(mid, n)
        if why:
            self.w.status(why)
            return
        webbrowser.open(self.lib.episode_url(mid, n))

    def _episode_menu(self, pos):
        row = self.episodes.itemAt(pos)
        if row is None:
            return
        mid, n = self.season_mid or self.mid, row.data(0, Qt.UserRole)
        menu = QMenu(self)
        menu.addAction(f"Mark watched up to episode {n}", lambda: (self.lib.set_progress(
            mid, n, None, self.lib.media_for(mid)), self.refresh()))
        menu.addAction("Open on aniplus", lambda: webbrowser.open(self.lib.episode_url(mid, n)))
        auto = getattr(self.w, "auto", None)
        if auto is not None and n not in self._downloaded(mid):
            menu.addAction("Download automatically (best free server)", lambda: self._auto_one(mid, n))
        if auto is not None:
            menu.addAction("Download the whole season automatically", lambda: self._auto_season(mid))
        dl = self._downloaded(mid)
        if n in dl:
            menu.addAction("Play downloaded file", lambda: self.w.play_file(dl[n], mid, n))
            import upscale_menu
            upscale_menu.add_actions(menu, self, [dl[n]], self.w, mid, n)
        if len(dl) > 1:
            import upscale_menu
            sub = menu.addMenu(f"Make 4K copies of all {len(dl)} downloaded episodes of this season")
            upscale_menu.add_make(sub, self, [dl[k] for k in sorted(dl)], self.w)
        menu.exec(self.episodes.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------ Auto 4K for this series
    def _copy_name(self, engine: str) -> str:
        import upscale
        return upscale.short_name(engine, upscale.mult_hz(upscale.smooth_mult(self.w.m.settings)))

    def auto_4k_menu(self):
        import upscale
        mid = self.mid
        cur = auto_4k_of(self.w.m.settings, mid)
        menu = QMenu(self)
        names = {e: upscale.full_name(e, self.w.m.settings) for e in upscale.ENGINES}
        menu.addAction("Every downloaded episode of this show gets a 4K copy:").setEnabled(False)
        for key, name in [("", "Off")] + list(names.items()):
            a = menu.addAction(name, lambda k=key: self.set_auto_4k(mid, k))
            a.setCheckable(True)
            a.setChecked(key == cur)
            if key and upscale.missing(key):
                a.setEnabled(False)
        if getattr(self.w, "auto", None) is not None:
            menu.addSeparator()
            sub = menu.addMenu("Download the whole season and make 4K copies")
            for key, name in names.items():
                sub.addAction(name, lambda k=key: (self.set_auto_4k(mid, k), self._auto_season(mid)))
        menu.exec(self.a4k_btn.mapToGlobal(QPoint(0, self.a4k_btn.height())))

    def set_auto_4k(self, mid: int, engine: str):
        """Auto 4K on (an engine) / off for this show; on = also the downloaded episodes you haven't watched."""
        s = self.w.m.settings
        d = dict(s.get("auto_4k") or {})
        if engine:
            d[str(mid)] = engine
        else:
            d.pop(str(mid), None)
        s["auto_4k"] = d
        self.w.m.save_settings()
        if engine:
            import upscale
            import upscale_menu
            dl = self._downloaded(mid)
            seen = (self.lib.entries.get(mid) or {}).get("progress") or 0
            todo = upscale_menu.queue(s, self.w.m.save_settings, [dl[n] for n in sorted(dl) if n > seen], engine)
            self.w.status(f"Auto {upscale.full_name(engine, s)}: every new episode of this show gets a 4K copy"
                          + (f"; {len(todo)} downloaded episodes you haven't watched are in the list now"
                             if todo else "") + " - progress at the bottom of the window.")
            if hasattr(self.w, "upscale_bar"):
                self.w.upscale_bar.refresh()
        else:
            self.w.status("Auto 4K off for this show (copies being made go on - cancel them at the bottom).")
        self.refresh()

    def _upscale(self, path: str):
        import upscale_dialog
        upscale_dialog.UpscaleDialog(self, source=path, settings=self.w.m.settings, save_settings=self.w.m.save_settings,
                                     colors=self.w.colors).exec()

    def _auto_clicked(self, on: bool):
        if not on:
            self.lib.set_auto(self.mid, False)
        elif not self.w.auto.turn_on(self, self.mid):
            self.auto_btn.setChecked(False)   # a complete season: it said why (and maybe queued what you asked)

    def _auto_season(self, mid: int):
        """Every episode that is out, not on this PC yet and not watched yet (your AniList progress), into the
        auto-download line. A watched one can still be fetched by itself (right-click it)."""
        dl = self._downloaded(mid)
        count = self.episodes.topLevelItemCount()
        seen = (self.lib.entries.get(mid) or {}).get("progress") or 0
        eps = [n for n in range(seen + 1, count + 1) if n not in dl and not self.lib.not_out(mid, n)]
        skipped = f" (episodes 1-{seen} skipped: already watched)" if seen else ""
        if not eps:
            self.w.status("Every episode that is out is already on this PC or watched." + skipped)
            return
        for n in eps:
            self._auto_one(mid, n, quiet=True)
        self.w.status(f"{len(eps)} episodes in the auto-download line{skipped} - Chrome tries the free servers for "
                      "each, in a minimized muted window, and the best one downloads by itself.")

    def _auto_one(self, mid: int, n: int, quiet: bool = False):
        def got(url, message):
            if "/episode/" not in (url or ""):
                self.w.status("No exact aniplus page for that episode yet - open the show on aniplus once.")
                return
            msg = self.w.auto.try_now(url, f"{self.title.text()} episode {n}")
            if not quiet:
                self.w.status(msg or f"Opening episode {n} in Chrome to try the free servers - the best one "
                                     "downloads by itself.")
        self.lib.watch_link(mid, n, got)

    # ------------------------------------------------------------------ about
    def _fill_about(self, d: dict):
        desc = clean_description(d.get("description") or "")
        self.about_text.setText(html.escape(desc).replace("\n", "<br>") if desc else "No description on AniList.")
        self.about_text.setTextFormat(Qt.RichText)
        while self.cast.count():
            item = self.cast.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for k, edge in enumerate((d.get("characters") or {}).get("edges") or []):
            node = edge.get("node") or {}
            va = ", ".join(v["name"]["full"] for v in edge.get("voiceActors") or [] if v.get("name"))
            box = QFrame()
            box.setObjectName("card")
            bh = QHBoxLayout(box)
            bh.setContentsMargins(8, 8, 10, 8)
            pic = QLabel()
            pic.setFixedSize(46, 64)
            bh.addWidget(pic)
            txt = QLabel(f"<b>{html.escape((node.get('name') or {}).get('full') or '')}</b><br>"
                         f"<span style='color:{self.c['muted']}'>{(edge.get('role') or '').title()}"
                         f"{(' · ' + html.escape(va)) if va else ''}</span>")
            txt.setWordWrap(True)
            bh.addWidget(txt, 1)
            self.cast.addWidget(box, k // 3, k % 3)
            url = (node.get("image") or {}).get("medium")
            if url:
                self.images.get(url, lambda pm, p=pic: p.setPixmap(_rounded(pm.scaled(
                    p.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation), p.size(), 6))
                    if not pm.isNull() else None)

    # ------------------------------------------------------------------ wallpapers
    def _build_wallpapers(self) -> QWidget:
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.kind_group = QButtonGroup(self)
        self.kind_buttons = {}
        for key, label in (("pc", "PC (wide)"), ("phone", "Phone (tall)")):
            b = QPushButton(label)
            b.setObjectName("chip")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False: self.search_walls())
            self.kind_group.addButton(b)
            self.kind_buttons[key] = b
            bar.addWidget(b)
        self.kind_buttons["pc"].setChecked(True)
        self.quality = QComboBox()
        for key, label in (("4k", "4K or bigger"), ("8k", "8K or bigger"), ("hd", "Full HD or bigger")):
            self.quality.addItem(label, key)
        self.quality.currentIndexChanged.connect(lambda _: self.search_walls())
        bar.addWidget(self.quality)
        self.wall_query = QLineEdit()
        self.wall_query.setPlaceholderText("Search pictures…")
        self.wall_query.returnPressed.connect(self.search_walls)
        bar.addWidget(self.wall_query, 1)
        go = QPushButton("Search")
        go.clicked.connect(self.search_walls)
        bar.addWidget(go)
        v.addLayout(bar)
        self.wall_info = QLabel("Pictures from wallhaven.cc (safe-for-work only) and AniList.")
        self.wall_info.setObjectName("muted")
        v.addWidget(self.wall_info)
        self.wall_list = QListWidget()
        self.wall_list.setViewMode(QListWidget.IconMode)
        self.wall_list.setResizeMode(QListWidget.Adjust)
        self.wall_list.setMovement(QListWidget.Static)
        self.wall_list.setIconSize(QSize(300, 170))
        self.wall_list.setSpacing(10)
        self.wall_list.setWordWrap(True)
        self.wall_list.itemDoubleClicked.connect(lambda it: self._wall_action("save"))
        self.wall_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.wall_list.customContextMenuRequested.connect(self._wall_menu)
        self.wall_list.currentRowChanged.connect(lambda _: self._wall_buttons())
        v.addWidget(self.wall_list, 1)
        acts = QHBoxLayout()
        self.save_btn = QPushButton("Save")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(lambda: self._wall_action("save"))
        self.desk_btn = QPushButton("Set as PC wallpaper")
        self.desk_btn.clicked.connect(lambda: self._wall_action("desktop"))
        self.open_btn = QPushButton("Open folder")
        self.open_btn.clicked.connect(self._open_wall_folder)
        for b in (self.save_btn, self.desk_btn, self.open_btn):
            b.setCursor(Qt.PointingHandCursor)
            acts.addWidget(b)
        acts.addStretch()
        v.addLayout(acts)
        self._wall_buttons()
        return box

    def _tab_changed(self, k: int):
        if self.tabs.tabText(k) == "Wallpapers" and not self.walls:
            self.search_walls()

    def _wall_name(self) -> str:
        g = next((g for g in self.lib.groups() if any(i["id"] == self.mid for i in g["items"])), None)
        d = self.details.get(self.mid) or {}
        t = d.get("title") or {}
        return (g["title"] if g else "") or t.get("english") or t.get("romaji") or title_of(self.lib.media_for(self.mid))

    def search_walls(self):
        if not self.wall_query.text().strip():
            self.wall_query.setText(self._wall_name())
        q = self.wall_query.text().strip()
        kind = "pc" if self.kind_buttons["pc"].isChecked() else "phone"
        quality = self.quality.currentData()
        self.wall_info.setText(f"Searching for {q}…")
        self.wall_list.clear()
        self.walls = []
        mid = self.mid
        run(self.bus, lambda: wallpapers.search(q, kind, quality),
            lambda res, err: self._got_walls(mid, kind, res, err))

    def _got_walls(self, mid, kind, res, err):
        if mid != self.mid:
            return
        items = list(res or [])
        d = self.details.get(mid) or {}
        if kind == "pc" and d.get("bannerImage"):   # AniList's own art (smaller, but official)
            items.append({"id": f"{mid}-banner", "url": d["bannerImage"], "thumb": d["bannerImage"], "width": 1900,
                          "height": 400, "source": "anilist"})
        if kind == "phone" and (d.get("coverImage") or {}).get("extraLarge"):
            u = d["coverImage"]["extraLarge"]
            items.append({"id": f"{mid}-cover", "url": u, "thumb": u, "width": 460, "height": 650,
                          "source": "anilist"})
        self.walls = items
        tall = kind == "phone"
        self.wall_list.setIconSize(QSize(170, 300) if tall else QSize(300, 170))
        n_big = len(res or [])
        if err:
            self.wall_info.setText(f"wallhaven.cc didn't answer ({err}). Only AniList's own art is shown.")
        elif not n_big:
            self.wall_info.setText("No pictures that big for this name - try another quality, or a shorter name "
                                   "(e.g. just the series name).")
        else:
            self.wall_info.setText(f"{n_big} picture{'s' if n_big != 1 else ''} from wallhaven.cc (safe-for-work only), biggest first. "
                                   "Double-click to save.")
        for it in items:
            label = f"{it['width']}×{it['height']}" + ("  ·  AniList" if it["source"] == "anilist" else "") + \
                ("  ·  8K" if it["width"] * it["height"] >= 7680 * 4320 * 0.9 else
                 "  ·  4K" if it["width"] * it["height"] >= 3840 * 2160 * 0.9 else "")
            row = QListWidgetItem(label)
            row.setData(Qt.UserRole, it)
            row.setSizeHint(QSize(190, 340) if tall else QSize(320, 210))
            self.wall_list.addItem(row)
            self.images.get(it.get("thumb_full") or it["thumb"], lambda pm, r=row: r.setIcon(pm.scaled(
                self.wall_list.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation)) if not pm.isNull() else None)
        self._wall_buttons()

    def _wall_buttons(self):
        has = self.wall_list.currentItem() is not None
        self.save_btn.setEnabled(has)
        self.desk_btn.setEnabled(has)

    def _wall_menu(self, pos):
        if self.wall_list.itemAt(pos) is None:
            return
        self.wall_list.setCurrentItem(self.wall_list.itemAt(pos))
        menu = QMenu(self)
        menu.addAction("Save", lambda: self._wall_action("save"))
        menu.addAction("Set as PC wallpaper", lambda: self._wall_action("desktop"))
        it = self.wall_list.currentItem().data(Qt.UserRole)
        if it.get("page"):
            menu.addAction("Open on wallhaven.cc", lambda: webbrowser.open(it["page"]))
        menu.exec(self.wall_list.viewport().mapToGlobal(pos))

    def _wall_action(self, what: str):
        row = self.wall_list.currentItem()
        if row is None:
            return
        it = row.data(Qt.UserRole)
        show = self._wall_name()
        self.wall_info.setText(f"Downloading {it['width']}×{it['height']}…")

        def done(path, err):
            if err or not path:
                self.wall_info.setText(f"Couldn't download it ({err}).")
                return
            if what == "desktop":
                ok = wallpapers.set_desktop(path)
                self.wall_info.setText(f"Set as your desktop wallpaper: {path}" if ok else
                                       f"Saved to {path}, but Windows didn't take it as wallpaper.")
            else:
                self.wall_info.setText(f"Saved: {path}  (for the phone: copy it from that folder)")
        run(self.bus, lambda: wallpapers.save(it, show), done)

    def _open_wall_folder(self):
        import os
        f = wallpapers.folder_for(self._wall_name())
        f.mkdir(parents=True, exist_ok=True)
        os.startfile(str(f))


def _rounded(pm: QPixmap, size: QSize, radius: int) -> QPixmap:
    out = QPixmap(size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size.width(), size.height()), radius, radius)
    p.setClipPath(path)
    p.drawPixmap((size.width() - pm.width()) // 2, (size.height() - pm.height()) // 2, pm)
    p.end()
    return out
