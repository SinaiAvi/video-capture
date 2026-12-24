"""Qt dialogs: download popup, settings, details."""

import os
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QTime, Qt, QTimer, Signal
from PySide6.QtWidgets import (QWidget, QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLayout, QLineEdit, QSizePolicy, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
                               QTimeEdit, QVBoxLayout, QWidget)

import jobs
import naming
from config import TIME_RE, get as setting, in_schedule
from fmt import fmt_duration, fmt_size
from paths import extension_dir


def _label(text: str = "", name: str | None = None, wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lb


def _banner(text: str, kind: str) -> QFrame:
    """Colored note box (info / warn / danger). A frame around a plain label, so long text wraps fully."""
    f = QFrame()
    f.setObjectName(f"banner_{kind}")
    f.setProperty("class", "banner")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(12, 9, 12, 9)
    f.label = _label(text, wrap=True)
    f.label.setAlignment(Qt.AlignLeft | Qt.AlignAbsolute | Qt.AlignVCenter)
    f.label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    lay.addWidget(f.label)
    return f


def _fit(dialog: QDialog, root: QVBoxLayout):
    """Make the window grow to fit wrapped text (Qt otherwise sizes wrapped labels too short)."""
    root.setSizeConstraint(QLayout.SetMinimumSize)


def _no_arrows(w):
    # (keeps its small chevron buttons: Qt 6.12 collapses the text field of a styled spin box without them)
    w.setMinimumWidth(120)
    return w


def _card() -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(10)
    return f, lay


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    i = 1
    while True:
        p = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not p.exists():
            return p
        i += 1


# ====================================================================== download popup
class DownloadDialog(QDialog):
    probed = Signal()   # a server was checked with ffprobe (from a thread)

    def __init__(self, parent, item: dict, settings: dict, on_download, already: list[dict]):
        super().__init__(parent)
        self._items_source = lambda: list(getattr(getattr(parent, "m", None), "items", []) or [])
        self.servers: list[dict] = []
        self._server_touched = False
        self._probing: set = set()
        self.item, self.info, self.settings, self.on_download = item, item["info"], settings, on_download
        self.setWindowTitle("Download video")
        self.setMinimumWidth(640)
        self.setAttribute(Qt.WA_DeleteOnClose)
        title, page = item.get("pageTitle") or "video", item.get("pageUrl", "")
        self.sub = naming.sub_folder(title, page)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)
        _fit(self, root)

        head = _label(naming.strip_site(title, page) or item["url"], "dialogTitle", wrap=True)
        root.addWidget(head)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        site = (page.split("/")[2] if page.count("/") >= 2 else "") or item["url"].split("/")[2]
        self.chip_len = _label("", "chip")
        for w in (_label(site, "chip"), self.chip_len):
            chips.addWidget(w)
        chips.addStretch()
        root.addLayout(chips)

        if already:
            a = already[0]
            more = f" and {len(already) - 1} more" if len(already) > 1 else ""
            root.addWidget(_banner(f"ℹ  Already downloaded: {Path(a['job']['output']).name} "
                                   f"({a['job']['quality']['label'].split(' · ')[0]}, "
                                   f"{fmt_size((a.get('result') or {}).get('size', 0))}){more}", "info"))

        # servers tried on this episode page: each one is a capture; the best is chosen (servers.py).
        # One compact row in the quality card (a card of its own made the window taller than the screen).
        self.server = QComboBox()
        self.server.activated.connect(self._server_picked)
        self.server.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.server.setMinimumContentsLength(20)
        self.server_label = _label("Server", "muted")
        self.probed.connect(self._fill_servers)

        card, lay = _card()
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self.quality = QComboBox()
        self.quality.addItems([q["label"] for q in self.info["qualities"]])
        self.quality.currentIndexChanged.connect(self._quality_changed)
        self.audio = QComboBox()
        subs = self.info["subs"]
        subs_text = ", ".join(s["label"] for s in subs) + "  (embedded in the file)" if subs else "None in this stream"
        subs_label = _label(subs_text, wrap=True)
        subs_label.setAlignment(Qt.AlignLeft | Qt.AlignAbsolute | Qt.AlignVCenter)  # Hebrew names: stay left
        grid.addWidget(self.server_label, 0, 0)
        grid.addWidget(self.server, 0, 1)
        for r, (name, w) in enumerate((("Quality", self.quality), ("Audio", self.audio),
                                       ("Subtitles", subs_label)), start=1):
            grid.addWidget(_label(name, "muted"), r, 0)
            grid.addWidget(w, r, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        root.addWidget(card)

        card2, lay2 = _card()
        g2 = QGridLayout()
        g2.setHorizontalSpacing(14)
        g2.setVerticalSpacing(10)
        self.name = QLineEdit(naming.default_name(title, page))
        self.folder = QLineEdit(jobs.default_folder(settings))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        g2.addWidget(_label("File name", "muted"), 0, 0)
        g2.addWidget(self.name, 0, 1, 1, 2)
        g2.addWidget(_label("Save to", "muted"), 1, 0)
        g2.addWidget(self.folder, 1, 1)
        g2.addWidget(browse, 1, 2)
        self.organize = QCheckBox(f"Sort into   {self.sub}\\" if self.sub else "Sort into series / season folders")
        self.organize.setChecked(bool(self.sub) and setting(settings, "organize"))
        self.organize.setEnabled(bool(self.sub))
        g2.addWidget(self.organize, 2, 1, 1, 2)
        g2.setColumnStretch(1, 1)
        lay2.addLayout(g2)
        self.final = _label("", "muted", wrap=True)
        lay2.addWidget(self.final)
        root.addWidget(card2)

        self.start_now = QCheckBox()
        if setting(settings, "schedule_enabled") and not in_schedule(settings):
            self.start_now.setText(f"Start now - ignore the {setting(settings, 'schedule_from')}–"
                                   f"{setting(settings, 'schedule_to')} schedule (recommended for links that expire)")
            root.addWidget(self.start_now)
        else:
            self.start_now.hide()

        self.warn = _banner("", "danger")
        self.warn.hide()
        root.addWidget(self.warn)

        btns = QHBoxLayout()
        btns.addStretch()
        later = QPushButton("Later")
        later.clicked.connect(self.reject)
        self.download_btn = QPushButton("Download")
        self.download_btn.setObjectName("primary")
        self.download_btn.setDefault(True)
        self.download_btn.clicked.connect(self._download)
        btns.addWidget(later)
        btns.addWidget(self.download_btn)
        root.addLayout(btns)

        for w in (self.name, self.folder):
            w.textChanged.connect(self._update_final)
        h = max(self.quality.sizeHint().height(), self.name.fontMetrics().height() + 16)
        for w in (self.name, self.folder, browse):
            w.setMinimumHeight(h)
        self.organize.toggled.connect(self._update_final)
        # the aniplus page is read a moment after the capture: then the exact season/episode is known
        self._page = (title, page)
        self._renames = 0
        self._rename_timer = QTimer(self)
        self._rename_timer.timeout.connect(self._exact_name)
        self._rename_timer.start(1000)
        self._quality_changed()
        self._show_warnings()
        self.add_server(item)

        # Pop up above the browser like IDM, then behave like a normal window.
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        QTimer.singleShot(1500, self._drop_top)

    # ------------------------------------------------------------------ servers
    def _siblings(self) -> list[dict]:
        page = self.item.get("pageUrl")
        if not page:
            return [self.item]
        out = []
        for it in self._items_source():
            if it.get("pageUrl") != page or it.get("job_state"):
                continue
            if it.get("hidden") or not (it.get("info") or it.get("status") == "error"):
                continue
            out.append(it)
        return out

    def add_server(self, item: dict):
        """Another server of the same episode was captured: compare, and switch to the best one unless the user
        picked a server by hand."""
        if all(x is not item for x in self.servers):
            self.servers.append(item)
        self._fill_servers()

    def _fill_servers(self):
        import servers
        for it in self._siblings():
            if all(x is not it for x in self.servers):
                self.servers.append(it)
        for it in self.servers:
            if (servers.needs_probe(it) or servers.needs_measure(it)) and id(it) not in self._probing:
                self._probe(it)
        ranked = servers.rank(self.servers)
        order = {id(it): n + 1 for n, it in enumerate(sorted(self.servers, key=lambda x: x.get("time") or 0))}
        self.server.blockSignals(True)
        self.server.clear()
        for k, it in enumerate(ranked):
            star = "★ " if k == 0 and servers.score(it)[0] and len(ranked) > 1 else ""
            busy = " · checking…" if id(it) in self._probing else ""
            name = it.get("server") or f"Server {order[id(it)]}"
            # Hebrew name kept apart (bidi isolate) so it doesn't swap places with the numbers
            self.server.addItem(f"{star}⁨{name}⁩ · {servers.label(it, short=True)}{busy}")
            self.server.setItemData(k, f"{name}: {servers.label(it)}", Qt.ToolTipRole)
        self.server.setCurrentIndex(next(k for k, it in enumerate(ranked) if it is self.item))
        self.server.blockSignals(False)
        self._ranked = ranked
        n = len(ranked)
        page = self.item.get("pageUrl") or ""
        show = n > 1 or "aniplus." in page
        self.server.setVisible(show)
        self.server_label.setVisible(show)
        self.server_label.setText(f"Server ({n})" if n > 1 else "Server")
        self.server.setToolTip(
            f"{n} servers of this episode, best first: working, has sound, resolution, then real bitrate "
            "(measured from a few pieces). You can pick another one." if n > 1 else
            "Play other free servers on the page: each one is added here and the best is picked for you.")
        self._real_quality()
        best = ranked[0]
        if not self._server_touched and best is not self.item and servers.score(best)[0]:
            self._switch(best)

    def _real_quality(self):
        """Show the measured bitrate in the quality list instead of the server's claim."""
        import servers
        from media_info import fmt_bitrate
        real = (self.item.get("measured") or {}).get("bitrate")
        qs = self.info.get("qualities") or []
        if not real or not qs:
            return
        uri = servers.media_playlist(self.item)
        for k, q in enumerate(qs):
            if q.get("uri") == uri and k < self.quality.count():
                parts = [p for p in q["label"].split(" · ") if "bps" not in p]
                parts.insert(1 if parts else 0, f"{fmt_bitrate(real)} (measured)")
                self.quality.setItemText(k, " · ".join(parts))

    def _probe(self, item: dict):
        import threading
        import servers
        from downloader import find_tool
        self._probing.add(id(item))

        def work():
            if servers.needs_probe(item):
                item["probe"] = servers.probe(item, find_tool("ffprobe"))
            if servers.needs_measure(item):
                item["measured"] = servers.measure(item)
            self._probing.discard(id(item))
            try:
                self.probed.emit()
            except RuntimeError:   # dialog closed meanwhile
                pass
        threading.Thread(target=work, daemon=True).start()

    def _server_picked(self, k: int):
        self._server_touched = True
        self._switch(self._ranked[k])

    def _switch(self, item: dict):
        if item is self.item or not item.get("info") or item["info"].get("role") == "error":
            return
        self.item, self.info = item, item["info"]
        self.quality.blockSignals(True)
        self.quality.clear()
        self.quality.addItems([q["label"] for q in self.info["qualities"]])
        self.quality.blockSignals(False)
        self._quality_changed()
        self.warn.hide()
        self.download_btn.setEnabled(True)
        self._show_warnings()
        self._fill_servers()

    def _drop_top(self):
        if self.isVisible():
            self.setWindowFlag(Qt.WindowStaysOnTopHint, False)
            self.show()

    def _q(self) -> dict:
        return self.info["qualities"][self.quality.currentIndex()]

    def _out(self) -> Path:
        return jobs.output_path(self.item, self.folder.text(), self.organize.isChecked(), self.name.text())

    def _exact_name(self):
        """Switch to the exact name (e.g. Part 2 episode 2 -> S04E14) once known, unless the user typed one."""
        self._renames += 1
        if self._renames > 20 or self.name.isModified():
            self._rename_timer.stop()
            return
        title, page = self._page
        name, sub = naming.default_name(title, page), naming.sub_folder(title, page)
        if name != self.name.text() or sub != self.sub:
            self.name.setText(name)
            self.sub = sub
            self.organize.setText(f"Sort into   {sub}\\" if sub else "Sort into series / season folders")
            self._update_final()

    def _update_final(self):
        out = self._out()
        text = f"Will be saved as:  {out}"
        try:
            probe = next(p for p in [out.parent, *out.parents] if p.exists())
            free = shutil.disk_usage(probe).free
            need = jobs.estimate(self.item, self._q()) * 2.1  # pieces + merged file at the same moment
            text += f"\nFree space on that drive: {fmt_size(free)}"
            if need and free < need:
                text += f"   ⚠ not enough - needs about {fmt_size(need)}"
        except (StopIteration, OSError):
            pass
        self.final.setText(text)

    def _quality_changed(self):
        q = self._q()
        self.tracks = jobs.audio_choices(self.info, q)
        self.audio.clear()
        if self.tracks:
            self.audio.addItems([t["label"] + ("" if t.get("uri") else "  (inside video)") for t in self.tracks])
            self.audio.setCurrentIndex(jobs.default_audio_index(self.tracks))
            self.audio.setEnabled(True)
        else:
            self.audio.addItem("Included in the video")
            self.audio.setEnabled(False)
        dur, est = self.info.get("duration") or 0, jobs.estimate(self.item, q)
        parts = ["Live stream" if self.info.get("live") else (fmt_duration(dur) if dur else "length unknown")]
        if est:
            parts.append(("≈ " if q.get("bandwidth") else "") + fmt_size(est))
        self.chip_len.setText("  ·  ".join(parts))
        self._update_final()

    def _show_warnings(self):
        warnings = list(self.info.get("warnings", []))
        if self.info.get("drm"):
            warnings.insert(0, "This video is DRM-protected and cannot be downloaded.")
            self.download_btn.setEnabled(False)
        if self.info.get("live"):
            warnings.append("This is a live stream: it can only be recorded from now on, not downloaded whole.")
        if warnings:
            self.warn.label.setText("\n".join("⚠  " + w for w in warnings))
            self.warn.show()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Save videos to", self.folder.text() or str(Path.home()))
        if d:
            self.folder.setText(str(Path(d)))

    def _download(self):
        out = self._out()
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.critical(self, "Folder", f"Cannot use this folder:\n{e}")
            return
        if out.exists():
            if QMessageBox.question(self, "File exists", f"{out.name} already exists.\nSave as a new copy instead?") \
                    != QMessageBox.Yes:
                return
            out = unique_path(out)
        self.settings["folder"] = self.folder.text().strip()
        if self.sub:
            self.settings["organize"] = self.organize.isChecked()
        job = jobs.make_job(self.item, self.settings, self.quality.currentIndex(),
                            self.audio.currentIndex() if self.tracks else None,
                            start_now=self.start_now.isChecked(), output=out)
        self.on_download(self.item, job)
        self.accept()


# ====================================================================== settings
class SettingsDialog(QDialog):
    TABS = ("Downloads", "Auto-download", "Accounts", "Phone", "App")

    def __init__(self, parent, settings: dict, on_save, tab: str = ""):
        super().__init__(parent)
        self.settings, self.on_save = settings, on_save
        self.setWindowTitle("Settings")
        self.setMinimumSize(560, 360)
        # one tab per area, each scrolls on its own; Save / Cancel stay at the bottom
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 16, 0, 12)
        outer.setSpacing(8)
        title = _label("Settings", "dialogTitle")
        title.setContentsMargins(22, 0, 22, 0)
        outer.addWidget(title)
        from PySide6.QtWidgets import QScrollArea, QTabWidget
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        outer.addWidget(self.tabs, 1)
        self._outer = outer
        self._pages: dict[str, QVBoxLayout] = {}
        for name in self.TABS:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # long texts wrap; nothing scrolls sideways
            inner = QWidget()
            inner.setObjectName("settingsInner")
            inner.setStyleSheet("QWidget#settingsInner { background: transparent; }")
            scroll.setWidget(inner)
            lay = QVBoxLayout(inner)
            lay.setContentsMargins(22, 14, 22, 8)
            lay.setSpacing(12)
            self._pages[name] = lay
            self.tabs.addTab(scroll, name)
        root = self._pages["Downloads"]
        avail = QApplication.primaryScreen().availableGeometry()
        self.resize(min(820, avail.width() - 60), min(760, avail.height() - 80))

        card, lay = _card()
        lay.addWidget(_label("Downloads", "sectionTitle"))
        g = QGridLayout()
        g.setHorizontalSpacing(14)
        self.speed = _no_arrows(QDoubleSpinBox())
        self.speed.setRange(0, 1000)
        self.speed.setDecimals(1)
        self.speed.setSuffix(" MB/s")
        self.speed.setSpecialValueText("Unlimited")
        self.speed.setValue(setting(settings, "speed_limit_mbps"))
        self.parallel = _no_arrows(QSpinBox())
        self.parallel.setRange(1, 5)
        self.parallel.setValue(setting(settings, "max_parallel"))
        g.addWidget(_label("Speed limit (all downloads)", "muted"), 0, 0)
        g.addWidget(self.speed, 0, 1)
        g.addWidget(_label("Downloads at the same time", "muted"), 1, 0)
        g.addWidget(self.parallel, 1, 1)
        g.setColumnStretch(2, 1)
        lay.addLayout(g)
        root.addWidget(card)

        card, lay = _card()
        lay.addWidget(_label("Schedule", "sectionTitle"))
        row = QHBoxLayout()
        self.sched = QCheckBox("Only download between")
        self.sched.setChecked(setting(settings, "schedule_enabled"))
        self.t_from, self.t_to = _no_arrows(QTimeEdit()), _no_arrows(QTimeEdit())
        for w, key in ((self.t_from, "schedule_from"), (self.t_to, "schedule_to")):
            w.setDisplayFormat("HH:mm")
            w.setTime(QTime.fromString(setting(settings, key), "HH:mm"))
        row.addWidget(self.sched)
        row.addWidget(self.t_from)
        row.addWidget(_label("and"))
        row.addWidget(self.t_to)
        row.addStretch()
        lay.addLayout(row)
        lay.addWidget(_banner("⚠  Some sites' links expire about 30 minutes after you play the video (aniplus "
                              "does). A download that waits longer than that for the schedule will fail - for those "
                              "sites tick \"Start now\" in the download window.", "warn"))
        root.addWidget(card)

        card, lay = _card()
        lay.addWidget(_label("Auto-download", "sectionTitle"))
        lay.addWidget(_label("Shows you switch it on for (show page, or right-click a show in Library): their next "
                             "episodes are fetched by themselves - Chrome opens the episode, the free servers are "
                             "tried, the best one is downloaded with no window to confirm. With the schedule above "
                             "on, this happens only between those hours (e.g. at night), so files are ready in the "
                             "morning. Chrome is started by itself when needed (Accounts tab); the PC must be "
                             "awake.", "muted", True))
        arow = QHBoxLayout()
        arow.addWidget(_label("Keep this many next episodes ready:"))
        self.ahead = _no_arrows(QSpinBox())
        self.ahead.setRange(1, 12)
        self.ahead.setValue(int(settings.get("auto_ahead") or 2))
        arow.addWidget(self.ahead)
        arow.addSpacing(18)
        arow.addWidget(_label("Try this many at once:"))
        self.auto_par = _no_arrows(QSpinBox())
        self.auto_par.setRange(1, 6)
        self.auto_par.setValue(int(settings.get("auto_parallel") or 3))
        self.auto_par.setToolTip("Episodes opened in Chrome at the same time (each in its own minimized, muted "
                                 "window - every stream is tied to its own tab, so files never get mixed up)")
        arow.addWidget(self.auto_par)
        arow.addStretch()
        lay.addLayout(arow)
        self.auto_subs = QCheckBox("Fetch Hebrew subtitles for downloads that have none")
        self.auto_subs.setChecked(settings.get("auto_subs") is None or bool(settings.get("auto_subs")))
        lay.addWidget(self.auto_subs)
        lay.addWidget(_label("Wizdom; OpenSubtitles too with a key. Not for aniplus - its subtitles are in the "
                             "picture.", "muted", True))
        self._pages["Auto-download"].addWidget(card)

        import disk_care   # free space, clean-up of watched episodes, wake the PC for the night run
        card, self._disk_save = disk_care.settings_card(self, settings)
        self._pages["Auto-download"].addWidget(card)

        self._accounts_tab(parent, settings)
        root = self._pages["App"]

        card, lay = _card()
        lay.addWidget(_label("Files and window", "sectionTitle"))
        self.organize = QCheckBox("Sort episodes into  <series>\\Season NN\\  folders")
        self.organize.setToolTip("The default for new downloads (each download window can change it)")
        self.organize.setChecked(setting(settings, "organize"))
        self.tray = QCheckBox("Minimizing the window hides it to the tray (notification area)")
        self.tray.setChecked(setting(settings, "minimize_to_tray"))
        self.notify = QCheckBox("Silent notification when a download finishes or fails")
        self.notify.setChecked(setting(settings, "notify"))
        for w in (self.organize, self.tray, self.notify):
            lay.addWidget(w)
        trow = QHBoxLayout()
        trow.addWidget(_label("Theme", "muted"))
        self.theme = QComboBox()
        self.theme.setMinimumWidth(140)
        self.theme.addItems(["Dark", "Light"])
        self.theme.setCurrentIndex(0 if setting(settings, "theme") == "dark" else 1)
        trow.addWidget(self.theme)
        trow.addStretch()
        lay.addLayout(trow)
        root.addWidget(card)

        import display_hz
        import upscale
        card, lay = _card()
        lay.addWidget(_label("4K copies", "sectionTitle"))
        hrow = QHBoxLayout()
        hrow.addWidget(_label("Make smooth copies for", "muted"))
        self.smooth_hz = QComboBox()
        self.smooth_hz.setMinimumWidth(240)
        now = display_hz.saved_hz()
        self.smooth_hz.addItem(f"This screen ({upscale.mult_hz(upscale.smooth_mult({}))} Hz)" if now >= 100 else
                               "This screen", 0)
        for hz in (120, 144):
            self.smooth_hz.addItem(f"{hz} Hz", hz)
        self.smooth_hz.setCurrentIndex(max(0, self.smooth_hz.findData(int(settings.get("smooth_hz") or 0))))
        hrow.addWidget(self.smooth_hz)
        hrow.addStretch()
        lay.addLayout(hrow)
        lay.addWidget(_label("The menus offer only this one. Copies you already have, or that are in the list, stay "
                             "as they are.", "muted", True))
        root.addWidget(card)

        import backup   # nightly export of the app's data (no sign-ins)
        from paths import DATA_DIR
        card, self._backup_save = backup.settings_card(self, settings, DATA_DIR)
        root.addWidget(card)

        card, lay = _card()
        lay.addWidget(_label("Browser extension", "sectionTitle"))
        lay.addWidget(_label("Needed once per browser: open chrome://extensions (or edge://extensions), turn on "
                             "Developer mode, click \"Load unpacked\" and choose the extension folder.", "muted", True))
        erow = QHBoxLayout()
        open_ext = QPushButton("Open extension folder")
        open_ext.clicked.connect(lambda: os.startfile(str(extension_dir())))
        copy_ext = QPushButton("Copy its path")
        copy_ext.clicked.connect(lambda: QApplication.clipboard().setText(str(extension_dir())))
        erow.addWidget(open_ext)
        erow.addWidget(copy_ext)
        erow.addStretch()
        lay.addLayout(erow)
        root.addWidget(card)

        if getattr(parent, "phone", None) is not None:   # Phone (Anime Tracker app): QR code, Tailscale
            from phone_link import settings_card
            self._pages["Phone"].addWidget(settings_card(parent.phone))
        for lay in self._pages.values():
            lay.addStretch(1)
        if tab in self.TABS:
            self.tabs.setCurrentIndex(self.TABS.index(tab))

        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        btns.setContentsMargins(22, 0, 22, 0)
        self._outer.addLayout(btns)

    # ------------------------------------------------------------------ Accounts tab
    def _accounts_tab(self, parent, settings: dict):
        page = self._pages["Accounts"]
        lib = getattr(parent, "lib", None)
        lp = getattr(parent, "library_page", None)

        card, lay = _card()
        lay.addWidget(_label("AniList (anime)", "sectionTitle"))
        self.al_text = _label("", "muted", True)
        lay.addWidget(self.al_text)
        row = QHBoxLayout()
        self.al_in = QPushButton("Sign in with AniList")
        self.al_in.setObjectName("primary")
        self.al_sync = QPushButton("Sync now")
        self.al_out = QPushButton("Sign out")
        if lp is not None:
            self.al_in.clicked.connect(lambda: (lp.sign_in(), self._accounts_refresh()))
            self.al_out.clicked.connect(lambda: (lp.sign_out(), self._accounts_refresh()))
        if lib is not None:
            self.al_sync.clicked.connect(lambda: (lib.sync(), lib.trakt_signed_in and lib.trakt_refresh()))
        for b in (self.al_in, self.al_sync, self.al_out):
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        page.addWidget(card)

        card, lay = _card()
        lay.addWidget(_label("Trakt (TV shows and movies that aren't anime)", "sectionTitle"))
        self.tr_text = _label("", "muted", True)
        lay.addWidget(self.tr_text)
        row = QHBoxLayout()
        self.tr_btn = QPushButton()
        if lp is not None:
            self.tr_btn.clicked.connect(lambda: (lp.trakt_button(), self._accounts_refresh()))
        row.addWidget(self.tr_btn)
        row.addStretch()
        lay.addLayout(row)
        self.tr_scrobble = QCheckBox("Live: show on Trakt what the PC player is playing (marked watched at the end)")
        self.tr_scrobble.setChecked(bool(setting(settings, "trakt_scrobble")))
        lay.addWidget(self.tr_scrobble)
        page.addWidget(card)

        card, lay = _card()
        lay.addWidget(_label("Netflix (every profile's history)", "sectionTitle"))
        lay.addWidget(_label("Read through Chrome with your own Netflix sign-in, in a minimized window - no profile "
                             "is switched, nothing is changed on Netflix. Shown in Library → TV & Movies.",
                             "muted", True))
        row = QHBoxLayout()
        self.nf_sync = QCheckBox("Every night at")
        self.nf_sync.setChecked(bool(setting(settings, "netflix_sync")))
        self.nf_hour = _no_arrows(QSpinBox())
        self.nf_hour.setRange(0, 23)
        self.nf_hour.setSuffix(":00")
        self.nf_hour.setValue(int(setting(settings, "netflix_hour")))
        nf_now = QPushButton("Sync now")
        if hasattr(parent, "netflix_sync_now"):
            nf_now.clicked.connect(lambda: (parent.netflix_sync_now(), self._accounts_refresh()))
        row.addWidget(self.nf_sync)
        row.addWidget(self.nf_hour)
        row.addSpacing(12)
        row.addWidget(nf_now)
        row.addStretch()
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Send to AniList / Trakt:"))
        self.nf_push = QComboBox()
        self.nf_push.addItems(["Automatically", "Ask me first (a list to tick)", "Don't send"])
        self.nf_push.setCurrentIndex({"auto": 0, "review": 1, "off": 2}.get(str(setting(settings, "netflix_push")), 0))
        row.addWidget(self.nf_push)
        if hasattr(parent, "netflix_review"):
            n_rev = len(getattr(getattr(parent, "lib", None), "netflix_review", []) or [])
            rev = QPushButton(f"Review ({n_rev})…")
            rev.setEnabled(bool(n_rev))
            rev.clicked.connect(lambda: (parent.netflix_review(), self._accounts_refresh()))
            row.addWidget(rev)
        row.addStretch()
        lay.addLayout(row)
        self.nf_text = _label("", "muted", True)
        lay.addWidget(self.nf_text)
        page.addWidget(card)

        card, lay = _card()
        lay.addWidget(_label("Chrome and the Library", "sectionTitle"))
        self.chrome_od = QCheckBox("Start Chrome by itself when needed, and close it after")
        self.chrome_od.setChecked(bool(setting(settings, "chrome_on_demand")))
        self.acc_line = QCheckBox("Show the accounts line at the top of the Library")
        self.acc_line.setChecked(settings.get("library_accounts_line", True) is not False)
        lay.addWidget(self.chrome_od)
        lay.addWidget(_label("For auto-download and the Netflix sync, in the background with your Chrome profile. "
                             "Only a Chrome the app started is closed - never one you are using.", "muted", True))
        lay.addWidget(self.acc_line)
        page.addWidget(card)
        self._lib, self._parent = lib, parent
        self._accounts_refresh()

    def _accounts_refresh(self):
        import time as _t
        lib, parent = self._lib, self._parent
        if lib is None:
            for w in (self.al_in, self.al_sync, self.al_out, self.tr_btn):
                w.setEnabled(False)
            return
        if lib.signed_in:
            self.al_text.setText(f"Signed in as {lib.user['name']}" + (f" - {lib.error}" if lib.error else ""))
        else:
            self.al_text.setText("Not signed in. Sign in to see and update your anime list here (the same list as "
                                 "on your phone)." + (f" {lib.error}" if lib.error else ""))
        self.al_in.setVisible(not lib.signed_in)
        self.al_sync.setVisible(lib.signed_in)
        self.al_out.setVisible(lib.signed_in)
        if not lib.trakt_client_id:
            self.tr_text.setText("No Trakt client id in settings.json.")
            self.tr_btn.setVisible(False)
        elif lib.trakt_signed_in:
            self.tr_text.setText(f"Connected as {lib.trakt_user.get('name')}"
                                 + (f" - {lib.trakt_error}" if lib.trakt_error else ""))
            self.tr_btn.setText("Disconnect")
        else:
            self.tr_text.setText("Not connected. Connect so what you watch here (and on other sites) is marked on "
                                 "Trakt.")
            self.tr_btn.setText("Connect Trakt")
        nf = getattr(parent, "netflix", None)
        if nf is not None:
            bits = [f"{p.get('name')}: {len(p.get('items') or [])}" + (f" ({p['error']})" if p.get("error") else "")
                    for p in nf.profiles.values()]
            when = _t.strftime("%d.%m %H:%M", _t.localtime(nf.last_run)) if nf.last_run else "never"
            state = "syncing now…" if nf.busy else f"last sync {when}"
            self.nf_text.setText(f"{state}" + (f" · {', '.join(bits)}" if bits else "")
                                 + (f" · {nf.last_error}" if nf.last_error else ""))

    def _save(self):
        f, t = self.t_from.time().toString("HH:mm"), self.t_to.time().toString("HH:mm")
        if not (TIME_RE.match(f) and TIME_RE.match(t)):
            QMessageBox.critical(self, "Settings", "Schedule times must look like 01:00 or 23:30.")
            return
        self.settings.update(
            speed_limit_mbps=float(self.speed.value()), max_parallel=int(self.parallel.value()),
            schedule_enabled=self.sched.isChecked(), schedule_from=f, schedule_to=t,
            organize=self.organize.isChecked(), minimize_to_tray=self.tray.isChecked(),
            notify=self.notify.isChecked(), theme="dark" if self.theme.currentIndex() == 0 else "light",
            auto_ahead=int(self.ahead.value()), auto_parallel=int(self.auto_par.value()),
            smooth_hz=self.smooth_hz.currentData(),
            auto_subs=self.auto_subs.isChecked(), netflix_sync=self.nf_sync.isChecked(),
            netflix_hour=int(self.nf_hour.value()), chrome_on_demand=self.chrome_od.isChecked(),
            trakt_scrobble=self.tr_scrobble.isChecked(),
            netflix_push=["auto", "review", "off"][self.nf_push.currentIndex()],
            library_accounts_line=self.acc_line.isChecked())
        self._backup_save(self.settings)
        msg = self._disk_save(self.settings)
        if msg.startswith("Couldn't"):
            QMessageBox.warning(self, "Settings", msg)
        elif msg and self.parent() and hasattr(self.parent(), "status"):
            self.parent().status(msg)
        self.on_save()
        self.accept()


# ====================================================================== details
def details_text(item: dict, group: str) -> str:
    info = item.get("info") or {}
    captured = datetime.fromtimestamp(item["time"] / 1000).strftime("%d/%m/%Y %H:%M:%S") if item.get("time") else ""
    lines = [f"Page:      {item.get('pageTitle', '')}", f"Page URL:  {item.get('pageUrl', '')}",
             f"Captured:  {captured}", f"Type:      {item['kind'].upper()} ({info.get('role', 'not analyzed')})",
             f"Status:    {item.get('status', '')}", "", "Stream URL:", item["url"], ""]
    if info.get("qualities"):
        lines.append("Qualities:")
        lines += [f"  {q['label']}" for q in info["qualities"]]
    if info.get("audio"):
        lines.append("Audio tracks:")
        lines += [f"  {a['label']}{'  [default]' if a.get('default') else ''}" for a in info["audio"]]
    if info.get("subs"):
        lines.append("Subtitles:")
        lines += [f"  {s['label']}" for s in info["subs"]]
    if item.get("job"):
        job = item["job"]
        lines += ["", f"Download:  {job['output']}", f"Quality:   {job['quality']['label']}",
                  f"Audio:     {(job.get('audio') or {}).get('label', 'inside the video')}",
                  f"Group:     {group}", f"State:     {item.get('job_state', '')}"]
        if item.get("finished_at"):
            lines.append(f"Finished:  {datetime.fromtimestamp(item['finished_at']).strftime('%d/%m/%Y %H:%M:%S')}")
        if item.get("error"):
            lines.append(f"Error:     {item['error']}")
        r = item.get("result") or {}
        if r.get("checks"):
            lines.append("Verification:")
            lines += [f"  ✓ {c}" for c in r["checks"]]
        if r.get("warnings"):
            lines.append("Notes:")
            lines += [f"  • {w}" for w in r["warnings"]]
    lines += ["", "Request headers (replayed when downloading):"]
    lines += [f"  {k}: {v}" for k, v in item.get("headers", {}).items()]
    return "\n".join(lines)


class DetailsDialog(QDialog):
    def __init__(self, parent, item: dict, group: str):
        super().__init__(parent)
        self.setWindowTitle("Details")
        self.resize(820, 560)
        self.setAttribute(Qt.WA_DeleteOnClose)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.addWidget(_label(naming.strip_site(item.get("pageTitle") or "", item.get("pageUrl", "")) or "Details",
                              "dialogTitle", True))
        text = QPlainTextEdit(details_text(item, group))
        text.setReadOnly(True)
        root.addWidget(text)
        row = QHBoxLayout()
        row.addStretch()
        copy = QPushButton("Copy all")
        copy.clicked.connect(lambda: (text.selectAll(), text.copy(), text.moveCursor(text.textCursor().Start)))
        close = QPushButton("Close")
        close.setObjectName("primary")
        close.clicked.connect(self.accept)
        row.addWidget(copy)
        row.addWidget(close)
        root.addLayout(row)


def confirm_remove(parent, count: int, leftover: int, finished_tab: bool) -> str | None:
    """Ask how to remove. Returns 'keep', 'delete' (also delete pieces) or None (cancel)."""
    box = QMessageBox(parent)
    box.setWindowTitle("Remove")
    msg = f"Remove {count} item(s) from the list?"
    if finished_tab:
        msg += "\n\nThe video files themselves are NOT deleted."
    box.setText(msg)
    if leftover:
        box.setInformativeText(f"These unfinished downloads have {fmt_size(leftover)} of downloaded pieces on disk.")
        delete = box.addButton(f"Remove and delete pieces ({fmt_size(leftover)})", QMessageBox.DestructiveRole)
        keep = box.addButton("Remove, keep pieces", QMessageBox.AcceptRole)
    else:
        delete = None
        keep = box.addButton("Remove", QMessageBox.AcceptRole)
    box.addButton(QMessageBox.Cancel)
    box.exec()
    clicked = box.clickedButton()
    if clicked is delete and delete is not None:
        return "delete"
    if clicked is keep:
        return "keep"
    return None
