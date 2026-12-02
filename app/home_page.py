"""Home page: what to watch now, at a glance (like the home screens of AniList / Plex / Trakt apps).

Rails of cover cards, built from the user's AniList list, the franchise data, downloads and this PC:
  Up next             Watching shows with episodes out you haven't seen first ("3 new"), then the rest of
                      Watching (most recent first), then videos on this PC stopped halfway
  This week           calendar: the next 7 days of episodes airing for shows on your list (AniList airing schedule)
  Downloaded          episodes downloaded but not watched yet
  New & coming        next seasons that are out (or announced, with a date) for shows you've finished
  Planned             your plan-to-watch list
Click a card = show page; right-click = Watch next / Play / Show page.
"""

import html
import os
import time
from datetime import datetime, timedelta

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

import anilist
from anilist import title_of
from show_page import Images, _Bus, _rounded, run

AIRING_QUERY = """query ($ids: [Int], $from: Int, $to: Int, $page: Int) { Page(page: $page, perPage: 50) {
  pageInfo { hasNextPage } airingSchedules(mediaId_in: $ids, airingAt_greater: $from, airingAt_lesser: $to,
  sort: TIME) { episode airingAt mediaId } } }"""
AIRING_REFRESH = 30 * 60
CARD_W, COVER_H = 132, 186


def fetch_airing(ids: list[int], start: int, end: int) -> list[dict]:
    api, out, page = anilist.AniList(None), [], 1
    for i in range(0, len(ids), 50):
        page = 1
        while page <= 5:
            d = api.query(AIRING_QUERY, {"ids": ids[i:i + 50], "from": start, "to": end, "page": page},
                          auth=False)["Page"]
            out += d.get("airingSchedules") or []
            if not (d.get("pageInfo") or {}).get("hasNextPage"):
                break
            page += 1
    return out


def aired_count(media: dict) -> int | None:
    """Episodes out now: next airing - 1 while airing, else the total."""
    nxt = media.get("nextAiringEpisode") or {}
    if nxt.get("episode"):
        return nxt["episode"] - 1
    if media.get("status") in ("FINISHED", None):
        return media.get("episodes")
    return None


class Card(QFrame):
    def __init__(self, page, title: str, line: str, cover_url: str | None, media_id: int | None = None,
                 progress: float | None = None, accent: str = "", on_click=None, menu=None):
        super().__init__()
        self.page, self.media_id, self.on_click, self.menu_fn = page, media_id, on_click, menu
        self.setObjectName("homeCard")
        self.setFixedWidth(CARD_W + 12)
        self.setCursor(Qt.PointingHandCursor)
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(4)
        self.pic = QLabel()
        self.pic.setFixedSize(CARD_W, COVER_H)
        self.pic.setStyleSheet("border-radius: 8px; background: rgba(127,127,127,0.15);")
        v.addWidget(self.pic)
        if accent:
            badge = QLabel(accent, self.pic)
            badge.setStyleSheet(f"background: {page.c['accent']}; color: {page.c['accent_text']}; border-radius: 8px;"
                                " padding: 2px 7px; font-weight: 600; font-size: 11px;")
            badge.adjustSize()
            badge.move(6, 6)
        if progress is not None:
            bar = QProgressBar()
            bar.setFixedHeight(4)
            bar.setTextVisible(False)
            bar.setRange(0, 1000)
            bar.setValue(int(max(0.0, min(1.0, progress)) * 1000))
            v.addWidget(bar)
        fm = QFontMetrics(self.font())
        t = QLabel(fm.elidedText(title, Qt.ElideRight, CARD_W * 2 - 20))
        t.setWordWrap(True)
        t.setFixedHeight(fm.height() * 2 + 2)
        t.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        t.setStyleSheet("font-weight: 600;")
        t.setToolTip(title)
        v.addWidget(t)
        sub = QLabel(line)
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        v.addWidget(sub)
        if cover_url:
            page.images.get(cover_url, self._cover)

    def _cover(self, pm):
        if not pm.isNull():
            try:
                self.pic.setPixmap(_rounded(pm.scaled(self.pic.size(), Qt.KeepAspectRatioByExpanding,
                                                      Qt.SmoothTransformation), self.pic.size(), 8))
            except RuntimeError:   # the card was replaced meanwhile
                pass

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.on_click:
            self.on_click()
        elif ev.button() == Qt.RightButton and self.menu_fn:
            self.menu_fn(self.mapToGlobal(ev.position().toPoint()))


class HomePage(QWidget):
    """window: the MainWindow (gives .lib, .m, .colors, .play_file(), .status(), .library_page)."""

    def __init__(self, window):
        super().__init__()
        self.w, self.lib = window, window.lib
        self.c = window.colors
        self.bus = _Bus()
        from pathlib import Path
        self.images = Images(Path(self.lib.data_dir) / "cache" / "img", self.bus)
        self.airing: list[dict] = []
        self._airing_at = 0.0
        self._airing_ids: tuple = ()
        self._airing_busy = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(self.scroll)
        self.body = None
        self.recolor()

    def recolor(self):
        c = self.c = self.w.colors
        self.setStyleSheet(f"""
            QScrollArea, QWidget#homeBody, QWidget#homeRow {{ background: transparent; }}
            QFrame#homeCard {{ background: transparent; border-radius: 10px; }}
            QFrame#homeCard:hover {{ background: {c['hover']}; }}
            QFrame#dayCol {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px; }}
            QFrame#dayCol[today="true"] {{ border: 1px solid {c['accent']}; }}
            QLabel#railTitle {{ font-size: 17px; font-weight: 700; }}
            QLabel#dayTitle {{ font-weight: 700; }}
            QPushButton#link {{ background: transparent; border: none; color: {c['accent']}; padding: 2px 6px; }}
        """)

    # ------------------------------------------------------------------ data
    def _list_ids(self, statuses=("CURRENT", "PLANNING", "PAUSED", "REPEATING")) -> list[int]:
        return [mid for mid, e in self.lib.entries.items() if e.get("status") in statuses]

    def _load_airing(self):
        ids = tuple(sorted(self._list_ids()))
        if self._airing_busy or not ids:
            return
        if ids == self._airing_ids and time.time() - self._airing_at < AIRING_REFRESH:
            return
        self._airing_busy = True
        now = int(time.time())
        start = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

        def done(res, err):
            self._airing_busy = False
            if err:
                return
            self.airing, self._airing_at, self._airing_ids = res, time.time(), ids
            try:
                self.lib.note_airing(res)    # past airings: each show's Hebrew subtitle delay
            except Exception:   # noqa: BLE001
                pass
            self.refresh()
        run(self.bus, lambda: fetch_airing(list(ids), start - 14 * 86400, now + 8 * 86400), done)

    def _cover(self, mid: int) -> str | None:
        m = (self.lib.entries.get(mid) or {}).get("media") or {}
        c = m.get("coverImage") or {}
        return c.get("large") or c.get("medium") or (self.lib.franchise.get(str(mid)) or {}).get("cover")

    # ------------------------------------------------------------------ build
    def refresh(self):
        if not self.isVisible() and self.body is not None:
            self._dirty = True
            return
        self._dirty = False
        self._load_airing()
        keep = self.scroll.verticalScrollBar().value()
        body = QWidget()
        body.setObjectName("homeBody")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 8, 12)
        v.setSpacing(18)
        if not self.lib.entries:
            msg = QLabel("Sign in with AniList (Library page) to see what's new, what airs this week and what to "
                         "watch next - all here.")
            msg.setWordWrap(True)
            msg.setObjectName("muted")
            v.addWidget(msg)
        else:
            self._rail(v, "Up next", self._new_episodes() + self._continue())
            self._calendar(v)
            self._rail(v, "Downloaded, not watched yet", self._downloaded())
            self._rail(v, "New & coming seasons", self._seasons())
            self._rail(v, "Planned", self._planned())
        v.addStretch()
        self.scroll.setWidget(body)
        self.body = body
        self.scroll.verticalScrollBar().setValue(keep)

    def showEvent(self, ev):
        super().showEvent(ev)
        if getattr(self, "_dirty", True):
            self.refresh()

    def _rail(self, v, title: str, cards: list):
        if not cards:
            return
        head = QHBoxLayout()
        t = QLabel(title)
        t.setObjectName("railTitle")
        head.addWidget(t)
        n = QLabel(str(len(cards)))
        n.setObjectName("muted")
        head.addWidget(n)
        head.addStretch()
        v.addLayout(head)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setFixedHeight(COVER_H + 108)
        row = QWidget()
        row.setObjectName("homeRow")
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        for c in cards:
            h.addWidget(c)
        h.addStretch()
        area.setWidget(row)
        v.addWidget(area)

    def _menu(self, mid: int):
        def show(pos: QPoint):
            menu = QMenu(self)
            menu.addAction("Show page", lambda: self.open_show(mid))
            menu.addAction("Watch next", lambda: self.watch_next(mid))
            dl = self._dl().get(mid, {})
            prog = (self.lib.entries.get(mid) or {}).get("progress") or 0
            nxt = [e for e in sorted(dl) if e > prog]
            if nxt:
                menu.addAction(f"Play downloaded episode {nxt[0]}", lambda: self.w.play_file(dl[nxt[0]], mid, nxt[0]))
            menu.exec(pos)
        return show

    def open_show(self, mid: int):
        page = getattr(self.w, "library_page", None)
        if page is not None:
            page.open_show(mid)

    def watch_next(self, mid: int):
        page = getattr(self.w, "library_page", None)
        if page is not None:
            page.set_filter("ALL")
            page.select_media(mid)
            page.do("next")

    def _dl(self) -> dict:
        try:
            return self.lib.downloaded(self.w.m.items)
        except Exception:
            return {}

    def _card(self, mid: int, line: str, accent: str = "", progress=None) -> Card:
        m = self.lib.media_for(mid)
        return Card(self, title_of(m) or f"#{mid}", line, self._cover(mid), mid, progress, accent,
                    on_click=lambda: self.open_show(mid), menu=self._menu(mid))

    # ------------------------------------------------------------------ rails
    def _watching(self) -> list[tuple[int, dict]]:
        rows = [(mid, e) for mid, e in self.lib.entries.items() if e.get("status") in ("CURRENT", "REPEATING")
                and not self._earlier_unfinished(mid)]
        return sorted(rows, key=lambda x: -(x[1].get("updatedAt") or 0))

    def _earlier_unfinished(self, mid: int) -> bool:
        """Cour 3 waits until Cour 2 is done: an earlier season/part on the list isn't completed yet."""
        line = self.lib.season_line(mid)
        ids = [i["id"] for i in line]
        if mid not in ids:
            return False
        for i in ids[:ids.index(mid)]:
            st = (self.lib.entries.get(i) or {}).get("status")
            if st in ("CURRENT", "REPEATING", "PAUSED", "PLANNING"):
                return True
        return False

    def _halfway(self) -> dict:
        """(AniList id, episode) -> file on this PC stopped halfway (any player, or the phone)."""
        out = {}
        for path in self.lib.continue_watching():
            try:
                t = self.lib.file_target(path)
            except Exception:   # noqa: BLE001
                t = None
            if t:
                out.setdefault((int(t[0]), int(t[1])), path)
        return out

    def _resume_card(self, mid: int, ep: int, halfway: dict):
        """A Watching show whose next episode is a file stopped halfway: ONE card, "Resume" plays it from there
        (instead of a show card + an "On this PC" card for the same episode)."""
        path = halfway.get((mid, ep))
        if not path:
            return None
        p = self.lib.progress_of(path)
        dur = p.get("dur") or 0
        left = max(0, int((dur - (p.get("pos") or 0)) // 60))
        c = self._card(mid, f"Episode {ep} · {left} min left", accent="Resume",
                       progress=(p.get("pos") or 0) / dur if dur else None)
        c.on_click = lambda pth=path: self.w.play_file(pth, mid, ep)
        return c

    def _new_episodes(self) -> list:
        out = []
        halfway = self._halfway()
        for mid, e in self._watching():
            m = self.lib.media_for(mid)
            aired, prog = aired_count(m), e.get("progress") or 0
            if aired and aired > prog:
                n = aired - prog
                card = self._resume_card(mid, prog + 1, halfway) or self._card(
                    mid, f"Episode {prog + 1}" + (f" – {aired}" if n > 1 else "") + " out",
                    accent=f"{n} new" if n > 1 else "New", progress=prog / (m.get("episodes") or aired or 1))
                out.append((n, card))
        return [c for _, c in out]

    def _continue(self) -> list:
        cards = []
        halfway = self._halfway()
        on_cards = set()   # files already shown on their show's card
        for mid, e in self._watching():
            m = self.lib.media_for(mid)
            prog, total = e.get("progress") or 0, m.get("episodes")
            aired = aired_count(m)
            if (mid, prog + 1) in halfway:
                on_cards.add(halfway[(mid, prog + 1)])
                if aired and aired > prog:
                    continue  # its Resume card is already in front
                cards.append(self._resume_card(mid, prog + 1, halfway))
                continue
            if aired is not None and prog >= aired and m.get("status") == "RELEASING":
                continue  # waiting for the next episode: it's in the calendar
            if aired and aired > prog:
                continue  # already in front, with its "new" badge
            cards.append(self._card(
                mid, f"Next: episode {prog + 1}" + (f" of {total}" if total else ""),
                progress=prog / total if total else None))
        for path in self.lib.continue_watching()[:12]:   # videos on this PC stopped halfway
            if path in on_cards:
                continue
            p = self.lib.progress_of(path)
            dur = p.get("dur") or 0
            name = os.path.splitext(os.path.basename(path))[0]
            left = max(0, int((dur - (p.get("pos") or 0)) // 60))
            cards.append(Card(self, name, f"On this PC · {left} min left", self.lib.picture_for_file(path), None,
                              (p.get("pos") or 0) / dur if dur else None, "Resume",
                              on_click=lambda pth=path: self.w.play_file(pth)))
        return cards

    def _downloaded(self) -> list:
        cards = []
        for mid, eps in self._dl().items():
            prog = (self.lib.entries.get(mid) or {}).get("progress") or 0
            new = sorted(e for e in eps if e > prog)
            if new:
                first = new[0]
                cards.append(Card(self, title_of(self.lib.media_for(mid)) or f"#{mid}",
                                  f"Episode {first}" + (f" + {len(new) - 1} more" if len(new) > 1 else ""),
                                  self._cover(mid), mid, None, "▶ Ready",
                                  on_click=lambda m=mid, f=first, p=eps[first]: self.w.play_file(p, m, f),
                                  menu=self._menu(mid)))
        return cards

    def _seasons(self) -> list:
        cards = []
        for g in self.lib.groups():
            nxt = g["next_missing"][0] if g["next_missing"] else None
            if not nxt:
                continue
            on = [i for i in g["items"] if (self.lib.entries.get(i["id"]) or {}).get("status")]
            if not on:
                continue
            if g["new_season"]:
                line, badge = f"{nxt['label']} is out", "New"
            elif nxt.get("status") == "NOT_YET_RELEASED":
                d = nxt.get("start") or {}
                when = "/".join(str(x) for x in (d.get("day"), d.get("month"), d.get("year")) if x)
                line, badge = f"{nxt['label']}" + (f" · {when}" if when else " · announced"), "Soon"
            else:
                continue
            title = g["title"]
            url = (self.lib.franchise.get(str(nxt["id"])) or {}).get("cover")
            cards.append(Card(self, title, line, url, nxt["id"], None, badge,
                              on_click=lambda m=nxt["id"]: self.open_show(m), menu=self._menu(nxt["id"])))
        return cards

    def _planned(self) -> list:
        rows = [(mid, e) for mid, e in self.lib.entries.items() if e.get("status") == "PLANNING"]
        rows.sort(key=lambda x: -(x[1].get("updatedAt") or 0))
        out = []
        for mid, e in rows[:30]:
            m = self.lib.media_for(mid)
            st = {"NOT_YET_RELEASED": "Not out yet", "RELEASING": "Airing"}.get(m.get("status") or "", "")
            size = "Movie" if m.get("format") == "MOVIE" else f"{m['episodes']} episodes" if m.get("episodes") else ""
            out.append(self._card(mid, " · ".join(x for x in (st, size) if x) or "Planned"))
        return out

    # ------------------------------------------------------------------ calendar
    def _calendar(self, v):
        head = QLabel("This week")
        head.setObjectName("railTitle")
        v.addWidget(head)
        start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        if not any(a["airingAt"] >= start for a in self.airing):   # (the list also has the last 2 weeks)
            note = QLabel("Loading what airs this week…" if self._airing_busy else
                          "Nothing from your list airs in the next 7 days.")
            note.setObjectName("muted")
            v.addWidget(note)
            return
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        days = {k: [] for k in range(7)}
        for a in self.airing:
            k = (datetime.fromtimestamp(a["airingAt"]).replace(hour=0, minute=0, second=0, microsecond=0) - today).days
            if 0 <= k < 7:
                days[k].append(a)
        grid = QGridLayout()
        grid.setSpacing(8)
        for k in range(7):
            col = QFrame()
            col.setObjectName("dayCol")
            col.setProperty("today", k == 0)
            cv = QVBoxLayout(col)
            cv.setContentsMargins(8, 8, 8, 8)
            cv.setSpacing(6)
            day = today + timedelta(days=k)
            name = "Today" if k == 0 else "Tomorrow" if k == 1 else day.strftime("%A")
            t = QLabel(f"{name}<br><span style='color:{self.c['muted']}; font-weight: 400'>"
                       f"{day.strftime('%d/%m')}</span>")
            t.setObjectName("dayTitle")
            cv.addWidget(t)
            for a in days[k]:
                cv.addWidget(self._air_row(a))
            if not days[k]:
                e = QLabel("—")
                e.setObjectName("muted")
                cv.addWidget(e)
            cv.addStretch()
            col.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            grid.addWidget(col, 0, k)
            grid.setColumnStretch(k, 1)
            col.setMinimumWidth(120)
            col.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # equal widths, names elided
        v.addLayout(grid)

    def _air_row(self, a: dict) -> QWidget:
        mid = a["mediaId"]
        w = QFrame()
        w.setObjectName("homeCard")
        w.setCursor(Qt.PointingHandCursor)
        h = QHBoxLayout(w)
        h.setContentsMargins(4, 4, 4, 4)
        h.setSpacing(6)
        pic = QLabel()
        pic.setFixedSize(34, 48)
        h.addWidget(pic)
        url = self._cover(mid)
        if url:
            self.images.get(url, lambda pm, p=pic: _safe_set(p, pm, 4))
        aired = a["airingAt"] <= time.time()
        when = datetime.fromtimestamp(a["airingAt"]).strftime("%H:%M")
        name = title_of(self.lib.media_for(mid)) or f"#{mid}"
        fm = QFontMetrics(self.font())
        sub, color, tip = subs_text(self.lib, mid, a["episode"], a["airingAt"])
        he = self.lib.hebrew_name(mid)
        txt = QLabel(f"<b>{html.escape(fm.elidedText(name, Qt.ElideRight, 120))}</b><br>"
                     f"<span style='color:{self.c['success'] if aired else self.c['muted']}'>"
                     f"{when} · Ep {a['episode']}{' aired' if aired else ''}</span>"
                     + (f"<br><span style='color:{self.c[color]}'>{html.escape(sub)}</span>" if sub else ""))
        txt.setToolTip("\n".join(x for x in (name, he, tip) if x))
        h.addWidget(txt, 1)
        w.mouseReleaseEvent = lambda ev, m=mid: self.open_show(m) if ev.button() == Qt.LeftButton else \
            self._menu(m)(w.mapToGlobal(ev.position().toPoint()))
        return w


def subs_text(lib, mid: int, ep: int, aired_at: int) -> tuple[str, str, str]:
    """(line, color key, tooltip) about the Hebrew subtitles of an episode: on aniplus already, or when expected
    (Japanese airing + this show's usual delay)."""
    if lib.on_aniplus(mid, ep):
        return "✓ on aniplus", "success", "Out with Hebrew subtitles on aniplus"
    d = lib.subs_delay(mid)
    if not d:
        return ("not on aniplus yet", "muted", "") if aired_at <= time.time() else ("", "muted", "")
    secs, own = d
    at = datetime.fromtimestamp(aired_at + secs)
    hours = secs / 3600
    tip = (f"Hebrew subtitles usually come {hours:.0f} h after Japan" if own else
           f"Usually about {hours:.0f} h after Japan (other shows - this one wasn't seen yet)")
    if at.timestamp() <= time.time():
        return "Hebrew subs: any time now", "warn", tip
    day = "today" if at.date() == datetime.now().date() else at.strftime("%a")
    return f"Hebrew subs ~{day} {at.strftime('%H:%M')}", "muted", tip


def _safe_set(label: QLabel, pm, radius: int):
    if pm.isNull():
        return
    try:
        label.setPixmap(_rounded(pm.scaled(label.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation),
                                 label.size(), radius))
    except RuntimeError:
        pass
