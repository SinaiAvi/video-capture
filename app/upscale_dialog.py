"""'Better picture' window: live Anime4K in the player vs a 4K file (fast Anime4K / best Real-ESRGAN).

Opened from the player (More -> Picture -> Compare...) and from an episode's right-click menu on a show page.
  * three cards side by side with the differences, for THIS video (its size and length) and THIS PC's speeds
    (upscale.DEFAULT_FPS measured here, replaced by real job speeds)
  * "See the difference": one frame of the video made three ways at 4K, the same crop side by side
  * how many 4K jobs there are, and a button to their own window (JobsWindow below: order, progress,
    pause / go on / cancel, open the folder, play)
"""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

import anime4k
import theme
import upscale

CARDS = [
    {"key": "live", "title": "Live in the player", "sub": "Anime4K, while you watch",
     "picture": "Very good: firm, clean lines, less blur. Same as the fast file.",
     "works": "Only in this app's player (on this PC).",
     "watching": "Uses the graphics card for every frame ({live_ms}).",
     "later": "Switch it on / off or change the level any time (E).", "button": "Use in the player"},
    {"key": "fast", "title": "4K file · Fast", "sub": "Anime4K, made once",
     "picture": "The same as live Anime4K, fixed at 4K.",
     "works": "Any player: TV, phone, VLC, other PCs.",
     "watching": "Nothing extra - it's a normal 4K video.",
     "later": "Fixed. Delete the file to get the space back.", "button": "Make 4K file"},
    {"key": "best", "title": "4K file · Best", "sub": "Real-ESRGAN AI, made once",
     "picture": "Best: redraws fine detail and removes compression damage the most. Can look a bit painted.",
     "works": "Any player: TV, phone, VLC, other PCs.",
     "watching": "Nothing extra - it's a normal 4K video.",
     "later": "Fixed. Can be paused, goes on after closing the app.", "button": "Make 4K file"},
    {"key": "smooth", "title": "4K 144 file · Smooth", "sub": "RIFE in-between frames + Anime4K, made once",
     "picture": "Anime4K 4K, and motion as smooth as a 144 Hz (or 120 Hz) screen can show. Fast moves can "
                "warp a little.",
     "works": "A 144 Hz / 120 Hz screen; any player that keeps up with 4K at 144 fps.",
     "watching": "Nothing extra to calculate - but 6x the frames of a normal video.",
     "later": "Fixed. Can be paused, goes on after closing the app.", "button": "Make 4K 144 file"},
    {"key": "smooth_best", "title": "4K 144 file · Best", "sub": "RIFE in-between frames + Real-ESRGAN, made once",
     "picture": "The Best (Real-ESRGAN) picture with 144 Hz (or 120 Hz) motion. Fast moves can warp a little.",
     "works": "A 144 Hz / 120 Hz screen; any player that keeps up with 4K at 144 fps.",
     "watching": "Nothing extra to calculate - but 6x the frames of a normal video.",
     "later": "Fixed. The slowest to make: meant for a big graphics card. Can be paused.",
     "button": "Make 4K 144 Best file"},
]
ROWS = [("Picture", "picture"), ("Wait before watching", "wait"), ("Disk space", "disk"), ("Works in", "works"),
        ("While watching", "watching"), ("Later", "later")]


class _Bridge(QObject):
    done = Signal(dict)


def _label(text: str, name: str = "", wrap: bool = True) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lb


class UpscaleDialog(QDialog):
    def __init__(self, parent=None, source: str = "", settings: dict | None = None, save_settings=None,
                 colors: dict | None = None, at: float | None = None, on_use_live=None):
        super().__init__(parent)
        self.setWindowTitle("Better picture: live upscaling or a 4K file")
        self.c = colors or getattr(parent, "colors", None) or theme.DARK
        self.setStyleSheet(theme.stylesheet(self.c))
        self.src = source
        self.settings = settings if settings is not None else {}
        self.save_settings = save_settings or (lambda: None)
        self.on_use_live = on_use_live
        self.jobs = upscale.jobs(self.settings, self.save_settings)
        self.info = {"w": 0, "h": 0, "duration": 0.0}
        try:
            if source and os.path.exists(source):
                self.info = upscale.probe(source)
        except Exception:  # noqa: BLE001 - the window still explains the options
            pass
        self.at = at if at is not None else self.info["duration"] * 0.4
        self.bridge = _Bridge()
        self.bridge.done.connect(self._preview_done)
        self.images: dict[str, QImage] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(14)

        root.addWidget(_label("Better picture: live upscaling or a 4K file", "dialogTitle"))
        h, dur = self.info["h"], self.info["duration"]
        what = f"{Path(source).stem}  ·  {self.info['w']}×{h}  ·  {round(dur / 60)} min" if h else "No video chosen"
        info_lb = _label("‎" + what, "muted")    # left-to-right even with a Hebrew file name
        info_lb.setAlignment(Qt.AlignLeft)
        root.addWidget(info_lb)
        if h >= 2000:
            root.addWidget(_label("This video is 4K already - there is nothing to gain here.", "muted"))

        # ------------------------------------------------------------ the three options
        grid = QGridLayout()              # live + the 4K files on top, the 144 fps files below
        grid.setSpacing(12)
        self.buttons: dict[str, QPushButton] = {}
        for i, card in enumerate(CARDS):
            if card["key"] in ("smooth", "smooth_best"):
                grid.addWidget(self._card(card), 1, 0 if card["key"] == "smooth" else 1)
            else:
                grid.addWidget(self._card(card), 0, i)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        root.addLayout(grid)
        gl = QHBoxLayout()
        gl.addWidget(QLabel("4K files are made on:"))
        self.gpu_box = QComboBox()
        gs = upscale.gpus()
        cur = upscale.chosen_gpu(self.settings)
        for g in gs:
            self.gpu_box.addItem(upscale.gpu_text(g), g["name"])
        if not gs:
            self.gpu_box.addItem(upscale.gpu_text(None), "")
        if cur:
            self.gpu_box.setCurrentIndex(max(0, self.gpu_box.findData(cur["name"])))
        self.gpu_box.setEnabled(len(gs) > 1)
        self.gpu_box.setToolTip("The graphics chip (GPU) that runs Anime4K / Real-ESRGAN - never the CPU. With a "
                                "separate graphics card it is picked first. The live player uses the chip Windows "
                                "gives it (Settings → System → Display → Graphics).")
        self.gpu_box.currentIndexChanged.connect(self._gpu_chosen)
        gl.addWidget(self.gpu_box)
        gl.addStretch(1)
        root.addLayout(gl)
        root.addWidget(_label("Times are for this PC and get exact after its first 4K file. A 4K file only adds detail on a screen or TV bigger than "
                              "the video - on this laptop's screen live Anime4K looks the same.", "muted"))

        # ------------------------------------------------------------ see the difference
        prev = QFrame()
        prev.setObjectName("card")
        pl = QVBoxLayout(prev)
        pl.setContentsMargins(16, 14, 16, 14)
        top = QHBoxLayout()
        top.addWidget(_label("See the difference on this video", "sectionTitle", wrap=False))
        top.addStretch(1)
        top.addWidget(QLabel("at"))
        self.time_box = QSpinBox()
        self.time_box.setRange(0, max(1, int(dur)))
        self.time_box.setValue(int(self.at))
        self.time_box.setSuffix(" s")
        self.time_box.setMinimumWidth(110)
        top.addWidget(self.time_box)
        self.prev_btn = QPushButton("Show one frame three ways")
        self.prev_btn.setObjectName("primary")
        self.prev_btn.clicked.connect(self.make_preview)
        self.prev_btn.setEnabled(bool(h))
        top.addWidget(self.prev_btn)
        pl.addLayout(top)
        self.prev_note = _label("Makes the same frame at 4K: just enlarged, Anime4K (live and fast file), "
                                "Real-ESRGAN (best file) - about 10 seconds.", "muted")
        pl.addWidget(self.prev_note)
        row = QHBoxLayout()
        self.shots: dict[str, QLabel] = {}
        for key, name in (("original", "Just enlarged (normal)"), ("anime4k", "Anime4K (live / fast file)"),
                          ("esrgan", "Real-ESRGAN (best file)")):
            col = QVBoxLayout()
            col.addWidget(_label(name, "sectionTitle", wrap=False))
            shot = QLabel()
            shot.setMinimumSize(360, 203)
            shot.setAlignment(Qt.AlignCenter)
            shot.setStyleSheet(f"background: {self.c['surface2']}; border-radius: 8px;")
            col.addWidget(shot)
            self.shots[key] = shot
            row.addLayout(col, 1)
        pl.addLayout(row)
        self.zoom = QComboBox()
        self.zoom.addItems(["Middle of the picture", "Top left", "Top right", "Bottom (subtitles)", "Whole frame"])
        self.zoom.currentIndexChanged.connect(self._show_shots)
        zl = QHBoxLayout()
        zl.addWidget(QLabel("Show:"))
        zl.addWidget(self.zoom)
        zl.addStretch(1)
        self.open_prev = QPushButton("Open the full 4K pictures")
        self.open_prev.setEnabled(False)
        self.open_prev.clicked.connect(lambda: os.startfile(self.prev_dir))
        zl.addWidget(self.open_prev)
        pl.addLayout(zl)
        root.addWidget(prev)

        root.addStretch(1)

        # the 4K jobs have their own window (JobsWindow): here only how many, and the way there
        self.jobs_sum = _label("", "muted", wrap=False)
        jobs_btn = QPushButton("4K files…")
        jobs_btn.setToolTip("Every 4K file being made or waiting: order (which goes first), pause, cancel, play")
        jobs_btn.clicked.connect(lambda: open_jobs_window(self.parent() or self, self.settings, self.save_settings,
                                                          self.c))
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        bl = QHBoxLayout()
        bl.setContentsMargins(22, 0, 22, 14)
        bl.addWidget(self.jobs_sum)
        bl.addStretch(1)
        bl.addWidget(jobs_btn)
        bl.addWidget(close)
        outer.addLayout(bl)

        self.jobs.changed.connect(self._jobs_summary)
        self._jobs_summary()
        self.prev_dir = Path(tempfile.gettempdir()) / "VideoCapture-upscale-preview"
        self.resize(1240, 980)

    def _gpu_chosen(self, _i: int):
        self.settings["upscale_gpu"] = self.gpu_box.currentData() or ""
        self.save_settings()

    # ------------------------------------------------------------------ cards
    def _values(self, key: str) -> dict:
        h, dur = self.info["h"] or 1080, self.info["duration"] or 1440
        if key == "live":
            # measured full screen on this PC (Arc 140T, 2880x1800), Balanced: 720p ~5 ms, 1080p ~19 ms of 41
            ms = {720: "about 5 ms of the 41 ms a frame has", 1080: "about 19 ms of the 41 ms a frame has; "
                  "High quality is too heavy for 1080p here and steps down by itself"}[720 if h <= 800 else 1080]
            return {"wait": "None - starts at once.", "disk": "None.", "live_ms": ms}
        est = upscale.estimate(key, h, dur, settings=self.settings)
        fr = f"{est['fps']:.1f}" if est["fps"] >= 1 else f"{est['fps']:.2f}"
        wait = f"About {upscale.nice_time(est['seconds'])} for this episode ({fr} frames/s, {est['basis']})."
        if key in ("best", "smooth", "smooth_best"):
            wait += " The PC must stay on."
        return {"wait": wait, "disk": f"About {round(est['mb'])} MB for this episode (4K HEVC).", "live_ms": ""}

    def _card(self, card: dict) -> QFrame:
        f = QFrame()
        f.setObjectName("card")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        lay.addWidget(_label(card["title"], "sectionTitle"))
        lay.addWidget(_label(card["sub"], "muted"))
        vals = self._values(card["key"])
        g = QGridLayout()
        g.setVerticalSpacing(8)
        g.setHorizontalSpacing(10)
        for r, (name, field) in enumerate(ROWS):
            text = vals.get(field) or card.get(field, "")
            text = text.format(**vals)
            g.addWidget(_label(name, "muted"), r, 0, Qt.AlignTop)
            g.addWidget(_label(text), r, 1)
        g.setColumnStretch(1, 1)
        lay.addLayout(g)
        lay.addStretch(1)
        btn_row = QHBoxLayout()
        why = ""
        if card["key"] == "live":
            self.level = QComboBox()
            for k, name in anime4k.MODE_NAMES.items():
                self.level.addItem(name, k)
            cur = self.settings.get("player_anime4k") or "balanced"
            self.level.setCurrentIndex(list(anime4k.MODE_NAMES).index(cur))
            btn_row.addWidget(self.level)
            if self.info["h"] > 1100:
                why = "For videos up to 1080p."
        elif card["key"] == "fast":
            if not upscale.placebo_ffmpeg():
                why = "Needs the full ffmpeg: winget install Gyan.FFmpeg"
        elif card["key"] == "smooth":
            if not upscale.placebo_ffmpeg():
                why = "Needs the full ffmpeg: winget install Gyan.FFmpeg"
            elif not upscale.rife_exe():
                why = "RIFE is missing (tools\\rife)."
        elif card["key"] == "smooth_best":
            if not upscale.rife_exe():
                why = "RIFE is missing (tools\\rife)."
            elif not upscale.esrgan_exe():
                why = "Real-ESRGAN is missing (tools\\realesrgan)."
        elif not upscale.esrgan_exe():
            why = "Real-ESRGAN is missing (tools\\realesrgan)."
        if not why and card["key"] != "live" and self.info["h"] >= 2000:
            why = "The video is 4K already."
        if not why and card["key"] != "live" and not self.info["h"]:
            why = "Open it from an episode to make a 4K file."
        b = QPushButton(card["button"])
        b.setObjectName("primary")
        b.clicked.connect(lambda _=False, k=card["key"]: self.choose(k))
        b.setEnabled(not why)
        btn_row.addWidget(b, 1)
        self.buttons[card["key"]] = b
        lay.addLayout(btn_row)
        if why:
            lay.addWidget(_label(why, "muted"))
        return f

    def choose(self, key: str):
        if key == "live":
            level = self.level.currentData()
            self.settings["player_anime4k"] = level
            self.settings["player_picture"] = "anime4k"
            self.settings["player_picture_last"] = "anime4k"
            self.save_settings()
            if self.on_use_live:
                self.on_use_live(level)
            self.buttons["live"].setText("On - used in the player")
            return
        self.jobs.add(self.src, key, self.settings.get("player_anime4k") or "balanced",
                      mult=upscale.smooth_mult(self.settings))
        self.buttons[key].setText("Added - see 4K files…")

    def _jobs_summary(self):
        run = sum(1 for j in self.jobs.jobs if j["status"] == "running")
        wait = sum(1 for j in self.jobs.jobs if j["status"] in ("queued", "paused"))
        parts = ([f"{run} being made"] if run else []) + ([f"{wait} waiting"] if wait else [])
        self.jobs_sum.setText("4K files: " + (", ".join(parts) if parts else "none in progress"))

    # ------------------------------------------------------------------ preview
    def make_preview(self):
        self.prev_btn.setEnabled(False)
        self.prev_note.setText("Making the frame three ways...")
        at, src = float(self.time_box.value()), self.src
        level = self.level.currentData() if hasattr(self, "level") else "balanced"

        def work():
            try:
                res = upscale.preview(src, at, self.prev_dir, level)
            except Exception as e:  # noqa: BLE001
                res = {"error": str(e)}
            self.bridge.done.emit(res)

        threading.Thread(target=work, daemon=True).start()

    def _preview_done(self, res: dict):
        self.prev_btn.setEnabled(True)
        if "error" in res:
            self.prev_note.setText("Couldn't make the frame: " + res["error"][:200])
            return
        notes = []
        self.images = {}
        for k in ("original", "anime4k", "esrgan"):
            v = res.get(k, "")
            if v.startswith("error"):
                notes.append(f"{k}: {v[7:]}")
                self.shots[k].setText(v[7:])
            else:
                self.images[k] = QImage(v)
        self.prev_note.setText("Same spot of the same frame, shown 1:1 (one 4K pixel per screen pixel). "
                               + ("  " + "; ".join(notes) if notes else ""))
        self.open_prev.setEnabled(True)
        self._show_shots()

    def _show_shots(self):
        if not self.images:
            return
        first = next(iter(self.images.values()))
        W, H = first.width(), first.height()
        lab = self.shots["original"]
        dpr = lab.devicePixelRatioF()
        cw, ch = int(lab.width() * dpr), int(lab.width() * dpr * 9 / 16)
        zone = self.zoom.currentIndex()
        if zone == 4:
            rect = QRect(0, 0, W, H)
        else:
            cx, cy = {0: (W // 2, H * 2 // 5), 1: (W // 4, H // 4), 2: (W * 3 // 4, H // 4),
                      3: (W // 2, H * 7 // 8)}[zone]
            x = min(max(0, cx - cw // 2), W - cw)
            y = min(max(0, cy - ch // 2), H - ch)
            rect = QRect(x, y, cw, ch)
        for k, img in self.images.items():
            part = img.copy(rect).scaled(cw, ch, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pm = QPixmap.fromImage(part)
            pm.setDevicePixelRatio(dpr)
            self.shots[k].setPixmap(pm)
            self.shots[k].setMinimumHeight(int(ch / dpr))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        QTimer.singleShot(0, self._show_shots)

    def done(self, r):
        try:
            self.jobs.changed.disconnect(self._jobs_summary)
        except (RuntimeError, TypeError):
            pass
        super().done(r)


# ====================================================================== the 4K jobs window
_jobs_window: "JobsWindow | None" = None


def open_jobs_window(parent, settings: dict, save_settings, colors: dict | None = None) -> "JobsWindow":
    """One window for all 4K jobs (from the 4K bar's "All 4K files…" and the Better picture window); opening it
    again brings it to the front. It doesn't block the app."""
    global _jobs_window
    if _jobs_window is None:
        _jobs_window = JobsWindow(parent, settings, save_settings, colors)
    _jobs_window.show()
    _jobs_window.raise_()
    _jobs_window.activateWindow()
    return _jobs_window


class JobsWindow(QDialog):
    """Every 4K file being made or waiting, in the order they are made (top first): move a job up / down (a
    waiting job moved above the one being made takes over at once; that one waits, losing at most the piece in
    progress), pause / go on, cancel, and the finished ones: open the folder, play."""

    def __init__(self, parent, settings: dict, save_settings, colors: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("4K files")
        self.setModal(False)
        self.c = colors or getattr(parent, "colors", None) or theme.DARK
        self.setStyleSheet(theme.stylesheet(self.c))
        self.jobs = upscale.jobs(settings, save_settings)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(10)
        jt = QHBoxLayout()
        jt.addWidget(_label("4K files", "dialogTitle", wrap=False))
        jt.addStretch(1)
        clr = QPushButton("Clear finished")
        clr.clicked.connect(self.jobs.clear_finished)
        jt.addWidget(clr)
        root.addLayout(jt)
        root.addWidget(_label("Made one at a time, from the top. ▲ / ▼ change the order.", "muted"))
        self.job_box = QVBoxLayout()
        root.addLayout(self.job_box)
        root.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        bl = QHBoxLayout()
        bl.setContentsMargins(22, 0, 22, 14)
        bl.addStretch(1)
        bl.addWidget(close)
        outer.addLayout(bl)

        self.job_rows: dict[str, dict] = {}
        self._order: list[str] = []
        self._dirty = True
        self.jobs.changed.connect(self._mark)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh_jobs)
        self.timer.start(700)
        self._refresh_jobs()
        self.resize(900, 640)

    def _mark(self):
        self._dirty = True

    def _refresh_jobs(self):
        if not self._dirty:
            return
        self._dirty = False
        ids = [j["id"] for j in self.jobs.jobs]
        for jid in list(self.job_rows):
            if jid not in ids:
                self.job_rows.pop(jid)["w"].deleteLater()
        if not hasattr(self, "_empty"):
            self._empty = _label("No 4K files yet. They are saved in a \"4K\" folder next to the episode.", "muted")
            self.job_box.addWidget(self._empty)
        self._empty.setVisible(not ids)
        live = [j for j in self.jobs.jobs if j["status"] not in ("done", "cancelled")]
        for j in self.jobs.jobs:
            row = self.job_rows.get(j["id"]) or self._job_row(j)
            self._update_row(row, j, live)
        if ids != self._order:            # the list's order changed: the rows follow it
            self._order = ids
            for k, jid in enumerate(ids):
                self.job_box.removeWidget(self.job_rows[jid]["w"])
                self.job_box.insertWidget(k, self.job_rows[jid]["w"])

    def _job_row(self, j: dict) -> dict:
        w = QWidget()
        lay = QGridLayout(w)
        lay.setContentsMargins(0, 6, 0, 6)
        name = _label("‎" + f"{Path(j['src']).stem}  ·  {upscale.ENGINES[j['engine']]}")   # left, even Hebrew
        name.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        bar = QProgressBar()
        bar.setRange(0, 1000)
        bar.setTextVisible(False)
        bar.setFixedHeight(8)
        state = _label("", "muted")
        up, down = QPushButton("▲"), QPushButton("▼")
        up.setToolTip("Make it earlier")
        down.setToolTip("Make it later")
        for b in (up, down):
            b.setFixedWidth(40)
        pause, cancel, folder, play = (QPushButton(t) for t in ("Pause", "Cancel", "Open folder", "Play"))
        up.clicked.connect(lambda: self.jobs.move(j["id"], -1))
        down.clicked.connect(lambda: self.jobs.move(j["id"], 1))
        pause.clicked.connect(lambda: self._toggle(j["id"]))
        cancel.clicked.connect(lambda: self.jobs.cancel(j["id"]))
        folder.clicked.connect(lambda: os.startfile(str(Path(j["out"]).parent)))
        play.clicked.connect(lambda: os.startfile(j["out"]))
        lay.addWidget(name, 0, 0, 1, 7)
        lay.addWidget(bar, 1, 0)
        for i, b in enumerate((up, down, pause, cancel, folder, play)):
            lay.addWidget(b, 1, 1 + i)
        lay.addWidget(state, 2, 0, 1, 7)
        lay.setColumnStretch(0, 1)
        self.job_box.addWidget(w)
        row = {"w": w, "bar": bar, "state": state, "up": up, "down": down, "pause": pause, "cancel": cancel,
               "folder": folder, "play": play}
        self.job_rows[j["id"]] = row
        return row

    def _toggle(self, jid: str):
        j = self.jobs.get(jid)
        if j and j["status"] in ("paused", "failed"):
            self.jobs.resume(jid)
        else:
            self.jobs.pause(jid)

    def _update_row(self, row: dict, j: dict, live: list):
        st, done, total, fps = j["status"], j.get("done", 0), j.get("total", 0), j.get("fps", 0.0)
        row["bar"].setValue(int(1000 * done / total) if total else (1000 if st == "done" else 0))
        if st == "running":
            left = (total - done) / fps if fps and total else 0
            text = f"{100 * done / total:.0f}%" if total else "starting"
            if fps:
                text += f"  ·  {fps:.1f} frames/s  ·  {upscale.nice_time(left)} left"
        elif st == "done":
            text = f"Done  ·  {Path(j['out']).name}"
        elif st == "failed":
            text = "Failed: " + j.get("error", "")[:200]
        elif st == "paused":
            text = f"Paused at {100 * done / total:.0f}%" if total else "Paused"
        else:
            text = "Waiting for the one before it"
        row["state"].setText(text)
        row["pause"].setText("Go on" if st in ("paused", "failed") else "Pause")
        row["pause"].setVisible(st != "done")
        row["cancel"].setText("Remove" if st == "done" else "Cancel")
        row["folder"].setVisible(st == "done")
        row["play"].setVisible(st == "done")
        k = live.index(j) if j in live else -1
        row["up"].setVisible(k >= 0)
        row["down"].setVisible(k >= 0)
        row["up"].setEnabled(k > 0)
        row["down"].setEnabled(0 <= k < len(live) - 1)

    def closeEvent(self, ev):
        global _jobs_window
        self.timer.stop()
        try:
            self.jobs.changed.disconnect(self._mark)
        except (RuntimeError, TypeError):
            pass
        _jobs_window = None
        self.deleteLater()
        super().closeEvent(ev)
