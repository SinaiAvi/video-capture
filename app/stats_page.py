"""Stats page (sidebar "Stats"): how much you watch, at a glance.

Tiles (hours watched, episodes, shows finished, this week, this month, streak), episodes per week (12 weeks),
a "year in review" card, genres and top studios. Numbers come from stats.compute() over the AniList list,
AniList details + list activity (cached in cache/stats.json) and this PC's watch history.
"""

from datetime import datetime

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
                               QToolTip, QVBoxLayout, QWidget)

import stats
from anilist import title_of
from show_page import Images, _Bus, _rounded, run

MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def _hours(h: float) -> str:
    if h >= 100:
        return f"{h:,.0f}"
    return f"{h:.1f}".rstrip("0").rstrip(".") if h else "0"


def _days_text(h: float) -> str:
    d = h / 24
    return f"{d:.1f} days of video" if d >= 1 else f"{h * 60:.0f} minutes"


class Tile(QFrame):
    def __init__(self, label: str, value: str, sub: str = "", tip: str = ""):
        super().__init__()
        self.setObjectName("statTile")
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(2)
        a = QLabel(label)
        a.setObjectName("muted")
        b = QLabel(value)
        b.setObjectName("statValue")
        v.addWidget(a)
        v.addWidget(b)
        if sub:
            c = QLabel(sub)
            c.setObjectName("muted")
            c.setWordWrap(True)
            v.addWidget(c)
        v.addStretch()
        if tip:
            self.setToolTip(tip)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)


class WeekBars(QWidget):
    """Episodes per week, 12 vertical bars (oldest left), value on hover; the current week is labelled."""

    def __init__(self, weeks: list, colors: dict):
        super().__init__()
        self.weeks, self.c = weeks, colors
        self.setMinimumHeight(170)
        self.setMouseTracking(True)
        self._rects = []

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        top, bottom = 22, 22
        n = len(self.weeks) or 1
        slot = w / n
        bw = max(6.0, min(28.0, slot * 0.55))
        hi = max([x[1] for x in self.weeks] + [1])
        self._rects = []
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, f.pointSizeF() - 1))
        p.setFont(f)
        base = h - bottom
        p.setPen(QColor(self.c["border"]))
        p.drawLine(0, int(base) + 1, w, int(base) + 1)
        for i, (mon, n_eps) in enumerate(self.weeks):
            x = slot * i + (slot - bw) / 2
            bh = (base - top) * (n_eps / hi) if n_eps else 0
            r = QRectF(x, base - bh, bw, bh)
            self._rects.append((QRectF(slot * i, 0, slot, h), mon, n_eps))
            if bh > 0:
                rad = min(4.0, bw / 2, bh / 2)
                col = QColor(self.c["accent"])
                if i != len(self.weeks) - 1:
                    col.setAlphaF(0.75)
                _bar(p, r, rad, col, "bottom")
            if i == len(self.weeks) - 1 or n_eps == hi and n_eps:
                p.setPen(QColor(self.c["text"]))
                p.drawText(QRectF(slot * i - 10, base - bh - 18, slot + 20, 16), Qt.AlignCenter, f"{n_eps:g}")
            if i % 2 == len(self.weeks) % 2 or i == len(self.weeks) - 1:
                p.setPen(QColor(self.c["muted"]))
                lab = "This week" if i == len(self.weeks) - 1 else mon.strftime("%d/%m")
                p.drawText(QRectF(slot * i - 20, base + 4, slot + 40, 16), Qt.AlignHCenter | Qt.AlignTop, lab)
        p.end()

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        for r, mon, n_eps in self._rects:
            if r.contains(pos):
                QToolTip.showText(ev.globalPosition().toPoint(),
                                  f"Week of {mon.strftime('%d/%m/%Y')}: {n_eps:g} episode{'s' if n_eps != 1 else ''}",
                                  self)
                return
        QToolTip.hideText()


class HBars(QWidget):
    """Horizontal bars: [(label, value, tooltip)], longest first, value at the end of each bar."""

    ROW = 26

    def __init__(self, rows: list, colors: dict, unit: str = ""):
        super().__init__()
        self.rows, self.c, self.unit = rows, colors, unit
        self.setMinimumHeight(self.ROW * max(1, len(rows)) + 4)
        self.setMouseTracking(True)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        fm = p.fontMetrics()
        lw = min(170, max([fm.horizontalAdvance(r[0]) for r in self.rows] + [40]) + 12)
        vw = fm.horizontalAdvance("0000") + 8
        hi = max([r[1] for r in self.rows] + [1])
        for i, (label, val, _tip) in enumerate(self.rows):
            y = i * self.ROW
            p.setPen(QColor(self.c["text"]))
            p.drawText(QRectF(0, y, lw - 8, self.ROW), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(label, Qt.ElideRight, lw - 10))
            span = max(1.0, w - lw - vw)
            bw = max(3.0, span * val / hi)
            r = QRectF(lw, y + 7, bw, self.ROW - 14)
            _bar(p, r, min(4.0, bw / 2, r.height() / 2), QColor(self.c["accent"]), "left")
            p.setPen(QColor(self.c["muted"]))
            p.drawText(QRectF(lw + bw + 6, y, vw + 30, self.ROW), Qt.AlignVCenter | Qt.AlignLeft,
                       f"{val:g}{self.unit}")
        p.end()

    def mouseMoveEvent(self, ev):
        i = int(ev.position().y() // self.ROW)
        if 0 <= i < len(self.rows) and self.rows[i][2]:
            QToolTip.showText(ev.globalPosition().toPoint(), self.rows[i][2], self)
        else:
            QToolTip.hideText()


class StatsPage(QWidget):
    """window: the MainWindow (gives .lib, .colors, .library_page)."""

    def __init__(self, window):
        super().__init__()
        self.w, self.lib = window, window.lib
        self.c = window.colors
        self.bus = _Bus()
        from pathlib import Path
        self.images = Images(Path(self.lib.data_dir) / "cache" / "img", self.bus)
        self.cache = stats.StatsCache(self.lib.data_dir)
        self.busy, self.error = False, ""
        self.data: dict | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(self.scroll)
        self.body = None
        self._dirty = True
        self.recolor()

    def recolor(self):
        c = self.c = self.w.colors
        self.setStyleSheet(f"""
            QScrollArea, QWidget#statsBody {{ background: transparent; }}
            QFrame#statTile, QFrame#statCard {{ background: {c['surface']}; border: 1px solid {c['border']};
                border-radius: 12px; }}
            QFrame#reviewCard {{ border-radius: 14px; background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                stop:0 {c['accent']}, stop:1 {c['info']}); }}
            QFrame#reviewCard QLabel {{ color: {c['accent_text']}; background: transparent; }}
            QLabel#statValue {{ font-size: 26px; font-weight: 700; }}
            QLabel#cardTitle {{ font-size: 16px; font-weight: 700; }}
            QLabel#reviewBig {{ font-size: 34px; font-weight: 800; }}
            QPushButton#link {{ background: transparent; border: none; color: {c['accent']}; padding: 2px 6px; }}
        """)

    # ------------------------------------------------------------------ data
    def _is_anilist(self, path: str) -> bool:
        return bool(self.lib.file_target(path))

    def _compute(self) -> dict:
        local = stats.local_events(self.lib.local_progress, self._is_anilist)
        return stats.compute(self.lib.entries, self.cache.details, self.cache.activity, local)

    def load(self, force: bool = False):
        """Fetch what's missing from AniList (details of new shows, activity older than an hour) in the
        background, then show the numbers again."""
        if self.busy or not self.lib.entries:
            return
        ids = [mid for mid, e in self.lib.entries.items() if e.get("status")]
        missing = self.cache.missing_details(ids)
        uid = (self.lib.user or {}).get("id")
        want_act = bool(uid) and (force or self.cache.activity_stale(uid))
        if not missing and not want_act:
            return
        full = len(missing) == len(ids)
        self.busy = True
        api = self.lib.api_factory(self.lib.token)

        def work():
            det = stats.fetch_details(api, missing) if missing else None
            act = stats.fetch_activity(api, uid) if want_act else None
            return det, act

        def done(res, err):
            self.busy = False
            if err:
                self.error = str(err)
            else:
                self.error = ""
                det, act = res
                self.cache.update(details=det, activity=act, user_id=uid, full_details=full and det is not None)
            self._dirty = True
            self.refresh()
        run(self.bus, work, done)

    # ------------------------------------------------------------------ build
    def showEvent(self, ev):
        super().showEvent(ev)
        if self._dirty:
            self.refresh()

    def refresh(self):
        if not self.isVisible() and self.body is not None:
            self._dirty = True
            return
        self._dirty = False
        self.load()
        keep = self.scroll.verticalScrollBar().value()
        body = QWidget()
        body.setObjectName("statsBody")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 8, 12)
        v.setSpacing(16)
        if not self.lib.entries:
            msg = QLabel("Sign in with AniList (Library page) to see how much you watch: hours, streaks, genres, "
                         "studios and your year in review.")
            msg.setWordWrap(True)
            msg.setObjectName("muted")
            v.addWidget(msg)
        else:
            self.data = d = self._compute()
            self._build(v, d)
        v.addStretch()
        self.scroll.setWidget(body)
        self.body = body
        self.scroll.verticalScrollBar().setValue(keep)

    def fit(self, narrow: bool, short: bool):
        if narrow != getattr(self, "_narrow", False):
            self._narrow = narrow
            if self.isVisible():
                self.refresh()

    def _status_line(self, v):
        h = QHBoxLayout()
        at = self.cache.d.get("activity_at")
        txt = ("Reading your AniList history…" if self.busy else
               f"Couldn't reach AniList: {self.error}" if self.error else
               f"Updated {datetime.fromtimestamp(at).strftime('%H:%M')}" if at else "")
        lab = QLabel(txt)
        lab.setObjectName("muted")
        h.addWidget(lab)
        h.addStretch()
        b = QPushButton("Refresh")
        b.setObjectName("link")
        b.setCursor(Qt.PointingHandCursor)
        b.setEnabled(not self.busy)
        b.clicked.connect(lambda: self.load(force=True) or self.refresh())
        h.addWidget(b)
        v.addLayout(h)

    def _build(self, v, d: dict):
        self._status_line(v)
        grid = QGridLayout()
        grid.setSpacing(10)
        hrs = d["hours"]
        tiles = [
            Tile("Hours watched", _hours(hrs), _days_text(hrs),
                 f"Anime (AniList progress × episode length): {d['anime_hours']:.1f} h\n"
                 f"Other videos on this PC: {d['other_hours']:.1f} h"),
            Tile("Episodes", f"{d['episodes']:,}", "on your AniList list"),
            Tile("Shows finished", str(d["finished"]),
                 f"{d['statuses'].get('CURRENT', 0)} watching · {d['statuses'].get('PLANNING', 0)} planned"),
            Tile("This week", f"{d['this_week']}", f"episodes · {d['week_minutes'] / 60:.1f} h"),
            Tile("This month", f"{d['this_month']}", "episodes"),
            Tile("Streak", f"{d['streak']} day{'s' if d['streak'] != 1 else ''}",
                 (("✓ watched today" if d["watched_today"] else "watch today to keep it") if d["streak"] else
                  "watch an episode to start one") + f" · best {d['longest_streak']}"),
        ]
        cols = 3 if getattr(self, "_narrow", False) else 6   # a narrow window: two rows of three
        for i, t in enumerate(tiles):
            grid.addWidget(t, i // cols, i % cols)
        for i in range(cols):
            grid.setColumnStretch(i, 1)
        v.addLayout(grid)

        row = QHBoxLayout()
        row.setSpacing(12)
        weeks = self._card("Episodes per week")
        if d["has_activity"]:
            weeks.layout().addWidget(WeekBars(d["weeks"], self.c))
        else:
            n = QLabel("No dated history yet (AniList activity or videos watched on this PC).")
            n.setObjectName("muted")
            n.setWordWrap(True)
            weeks.layout().addWidget(n)
        row.addWidget(weeks, 3)
        row.addWidget(self._review(d["review"]), 2)
        v.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        g = self._card("Genres", "number of shows you've watched")
        if d["genres"]:
            g.layout().addWidget(HBars([(name, n, f"{name}: {n} show{'s' if n != 1 else ''}, {h:.0f} h")
                                        for name, n, h in d["genres"]], self.c))
        else:
            g.layout().addWidget(self._muted("Loading genres…" if self.busy else "No genres yet."))
        g.layout().addStretch()
        row2.addWidget(g, 1)
        s = self._card("Top studios", "number of shows")
        if d["studios"]:
            s.layout().addWidget(HBars([(name, n, f"{name}: {n} show{'s' if n != 1 else ''}")
                                        for name, n in d["studios"]], self.c))
        else:
            s.layout().addWidget(self._muted("Loading studios…" if self.busy else "No studios yet."))
        s.layout().addStretch()
        row2.addWidget(s, 1)
        v.addLayout(row2)
        try:
            v.addWidget(self._everything())
        except Exception:   # noqa: BLE001 - the rest of the page still shows
            from logs import log
            log.exception("watch log review")
        if d["missing_details"] and not self.busy:
            v.addWidget(self._muted(f"{d['missing_details']} shows without AniList details yet - "
                                    f"their episodes count as {stats.DEFAULT_MINUTES} min."))

    def _everything(self) -> QFrame:
        """All your watching this year, from the watch log: TV, movies and anime from every source and person."""
        year = datetime.now().year
        r = stats.watch_review(self.lib.watch_log.events(), year)
        f = self._card(f"All your watching in {year}", "every source - PC, phone / TV, Netflix (all profiles)")
        lay = f.layout()
        if not r["total"]:
            lay.addWidget(self._muted("Nothing in the watch log yet - it fills as you watch anywhere."))
            return f
        lay.addWidget(self._muted(
            f"<b>{r['episodes']:,}</b> episode{'s' if r['episodes'] != 1 else ''} ({r['anime']:,} anime) · "
            f"<b>{r['movies']}</b> movie{'s' if r['movies'] != 1 else ''} · "
            f"about <b>{_hours(r['hours'])}</b> hours" + (
                f" · busiest month: <b>{MONTHS[r['busiest_month'][0]]}</b>" if r["busiest_month"] else "")))
        row = QHBoxLayout()
        row.setSpacing(16)
        for title, rows in (("Most watched", [(n, c, f"{n}: {c} episodes") for n, c in r["top"]]),
                            ("Who", [(n, c, f"{n}: {c}") for n, c in r["who"]]),
                            ("Where", [(n, c, f"{n}: {c}") for n, c in r["sources"]])):
            col = QVBoxLayout()
            t = QLabel(title)
            t.setObjectName("muted")
            col.addWidget(t)
            col.addWidget(HBars(rows, self.c))
            col.addStretch()
            row.addLayout(col, 2 if title == "Most watched" else 1)
        lay.addLayout(row)
        if r["movies_list"]:
            lay.addWidget(self._muted("Movies: " + _esc(", ".join(r["movies_list"]))))
        return f

    def _muted(self, text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("muted")
        lab.setWordWrap(True)
        return lab

    def _card(self, title: str, sub: str = "") -> QFrame:
        f = QFrame()
        f.setObjectName("statCard")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        h = QHBoxLayout()
        t = QLabel(title)
        t.setObjectName("cardTitle")
        h.addWidget(t)
        if sub:
            s = QLabel(sub)
            s.setObjectName("muted")
            h.addWidget(s)
        h.addStretch()
        lay.addLayout(h)
        return f

    def _review(self, r: dict) -> QFrame:
        f = QFrame()
        f.setObjectName("reviewCard")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(4)
        t = QLabel(f"{r['year']} in review")
        t.setStyleSheet("font-size: 16px; font-weight: 700;")
        lay.addWidget(t)
        if not r["episodes"] and not r["finished"]:
            lay.addWidget(QLabel("Nothing dated this year yet."))
            lay.addStretch()
            return f
        big = QLabel(f"{_hours(r['hours'])} hours")
        big.setObjectName("reviewBig")
        lay.addWidget(big)
        lay.addWidget(QLabel(f"{r['episodes']} episodes · {len(r['finished'])} shows finished · "
                             f"{r['days']} days with an episode"))
        top = QHBoxLayout()
        top.setSpacing(10)
        if r["top_show"]:
            mid, n = r["top_show"]
            m = self.lib.media_for(mid)
            pic = QLabel()
            pic.setFixedSize(46, 64)
            top.addWidget(pic)
            url = ((m.get("coverImage") or {}).get("large") or (m.get("coverImage") or {}).get("medium")
                   or (self.lib.franchise.get(str(mid)) or {}).get("cover"))
            if url:
                self.images.get(url, lambda pm, p=pic: _set_pic(p, pm))
            txt = QLabel(f"Most watched<br><b>{_esc(title_of(m) or f'#{mid}')}</b><br>{n} episodes")
            txt.setWordWrap(True)
            top.addWidget(txt, 1)
            top_w = QWidget()
            top_w.setLayout(top)
            top_w.setCursor(Qt.PointingHandCursor)
            top_w.mouseReleaseEvent = lambda ev, i=mid: self._open(i)
            lay.addSpacing(6)
            lay.addWidget(top_w)
        bits = []
        if r["top_genre"]:
            bits.append(f"Favourite genre: <b>{_esc(r['top_genre'])}</b>")
        if r["busiest_month"]:
            mo, n = r["busiest_month"]
            bits.append(f"Busiest month: <b>{MONTHS[mo]}</b> ({n} episodes)")
        if r["longest_streak"] > 1:
            bits.append(f"Longest streak: <b>{r['longest_streak']} days</b>")
        if bits:
            info = QLabel("<br>".join(bits))
            info.setWordWrap(True)
            lay.addSpacing(6)
            lay.addWidget(info)
        lay.addStretch()
        return f

    def _open(self, mid: int):
        page = getattr(self.w, "library_page", None)
        if page is not None:
            page.open_show(mid)


def _bar(p: QPainter, r: QRectF, rad: float, col: QColor, base: str):
    """A bar with rounded data end and a square end on the baseline ("bottom" or "left")."""
    path = QPainterPath()
    if base == "bottom":
        path.moveTo(r.left(), r.bottom())
        path.lineTo(r.left(), r.top() + rad)
        path.quadTo(r.left(), r.top(), r.left() + rad, r.top())
        path.lineTo(r.right() - rad, r.top())
        path.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
        path.lineTo(r.right(), r.bottom())
    else:
        path.moveTo(r.left(), r.top())
        path.lineTo(r.right() - rad, r.top())
        path.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
        path.lineTo(r.right(), r.bottom() - rad)
        path.quadTo(r.right(), r.bottom(), r.right() - rad, r.bottom())
        path.lineTo(r.left(), r.bottom())
    path.closeSubpath()
    p.setPen(Qt.NoPen)
    p.fillPath(path, col)


def _esc(s: str) -> str:
    import html
    return html.escape(s or "")


def _set_pic(label: QLabel, pm):
    if pm.isNull():
        return
    try:
        label.setPixmap(_rounded(pm.scaled(label.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation),
                                 label.size(), 6))
    except RuntimeError:
        pass
