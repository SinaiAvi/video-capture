"""Built-in video player (Qt Multimedia, FFmpeg inside: MKV/MP4/WebM/AVI, H.264/HEVC/AV1, ...).

- Subtitles: embedded text tracks and files (.srt/.vtt/.ass/.ssa, also found next to the video), online
  search, drawn by us (size, colour, background box, position), a second line (dual subtitles).
- Subtitle timing: delay buttons and keys, automatic sync to the voices (`subsync.py`: shift, frame-rate
  speed, cuts/ads), manual sync by marking spoken lines, undo. A synced copy is saved next to the video
  ('<video>.<lang>.synced.srt') and chosen again next time; delay, subtitles and audio track are remembered
  per file, delay and languages per show (`player_memory.py`).
- Fullscreen: the video fills the screen; the controls float over it only when the mouse is at the bottom
  and disappear (with the mouse pointer) after a moment without movement.
- Resume, speed, intro/recap/credits skip from real data, next episode with countdown, screenshot,
  A-B repeat, always on top, keyboard help (F1).
- At 85% of an episode it reports "watched" once (on_watched callback).
- Mini player (P): the window becomes a small frameless always-on-top picture-in-picture window in the corner
  of the screen, playback goes on; drag it anywhere, resize from the corner, double-click / ⤢ = back.
- Chapter marks: the intro / recap / credits times (AniSkip / IntroDB) are drawn on the seek bar.
- Picture (More menu, E = on/off): Normal / Sharpen (CAS shader, 720p and lower, `sharpen.py`) /
  Anime4K live upscaling (neural-net shaders, Fast / Balanced / High quality, `anime4k.py`); steps down a
  level by itself when the GPU is too slow for the video. "Compare..." opens `upscale_dialog.py`.
"""

import bisect
import html
import threading
import time
from pathlib import Path

from PySide6.QtCore import QMetaObject, QEvent, QObject, QPoint, QSizeF, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QKeySequence, QPainter, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFrame, QGraphicsDropShadowEffect, QGraphicsScene, QGraphicsTextItem,
                               QGraphicsView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QSizeGrip, QSlider, QStyle, QStyleOptionSlider, QToolButton,
                               QToolTip,
                               QVBoxLayout, QWidget)

import subsync
import theme
from player_memory import PlayerMemory, sub_lang

WATCHED_FRACTION = 0.85
SUB_EXT = subsync.SUB_EXT
IDLE_HIDE = 2.5          # s without mouse movement -> fullscreen controls and pointer disappear
REACTION = 0.3           # s: people press the key a bit after a line starts (manual sync)
STYLE_DEFAULT = {"size": 26, "color": "#ffffff", "box": False, "pos": 6}
COLORS = [("White", "#ffffff"), ("Yellow", "#ffe14d"), ("Light blue", "#9fe0ff"), ("Light green", "#b4f5a6")]

KEYS = [("Space / click", "Play / pause"), ("← / →", "Back / forward 10 s"), ("Shift + ← / →", "Back / forward 60 s"),
        ("↑ / ↓, wheel", "Volume"), ("M", "Mute"),
        ("Ctrl+N", "Even out the volume (night mode)"), ("F / double-click", "Fullscreen"), ("Esc", "Leave fullscreen"),
        ("S", "Skip intro / recap / credits"), ("N", "Next episode"), ("[ / ]", "Subtitles 0.1 s earlier / later"),
        ("Ctrl + [ / ]", "Subtitles 1 s earlier / later"), ("A", "Auto-sync subtitles to the voices"),
        ("J", "Manual sync: mark the line just spoken"), ("Ctrl+Z", "Undo subtitle sync"),
        ("V", "Subtitles on / off"), ("= / -", "Subtitles bigger / smaller"),
        ("Shift + ↑ / ↓", "Subtitles higher / lower"), ("Shift+S", "Screenshot"), ("B", "A-B repeat (set A, B, off)"),
        ("T", "Always on top"), ("P", "Mini player (picture-in-picture)"), ("E", "Picture: Sharpen / Anime4K on / off"),
        ("I", "Upscaling stats: how many of the video's frames are upscaled live, sizes, GPU time"),
        ("F1 / ?", "This help")]
SEG_COLORS = {"intro": "#7c8cff", "recap": "#9aa3b5", "credits": "#fbbf24"}
SEG_NAMES = {"intro": "Intro", "recap": "Recap", "credits": "Credits"}


# ----------------------------------------------------------------------------- subtitle files
def parse_subtitles(path: Path) -> list[tuple[float, float, str]]:
    """[(start, end, text)] from an .srt/.vtt/.ass/.ssa file (styling dropped)."""
    return subsync.parse_file(Path(path))


def find_subtitle_files(video: Path) -> list[Path]:
    """Subtitle files next to the video with the same name (e.g. 'Show S01E02.he.srt'); synced copies first."""
    stem = video.stem.lower()
    try:
        found = [p for p in video.parent.iterdir()
                 if p.suffix.lower() in SUB_EXT and p.name.lower().startswith(stem)]
    except OSError:
        return []
    return sorted(found, key=lambda p: (".synced." not in p.name.lower(), p.name.lower()))


def fmt_time(ms: int) -> str:
    s = max(0, int(ms) // 1000)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


class _Bridge(QObject):
    """Worker threads -> GUI thread (queued signal)."""
    sig = Signal(str, object)


class SeekSlider(QSlider):
    """Click jumps right there; hovering shows the time under the mouse."""

    def __init__(self, player_window):
        super().__init__(Qt.Horizontal)
        self.pw = player_window
        self.setMouseTracking(True)

    def _value_at(self, x: int) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), x - groove.x() - handle.width() // 2,
                                              max(1, groove.width() - handle.width()))

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.maximum() > 0:
            v = self._value_at(int(ev.position().x()))
            self.setValue(v)
            self.sliderMoved.emit(v)
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self.maximum() > 0:
            self.pw._hover_seek(self._value_at(int(ev.position().x())), ev.globalPosition().toPoint())
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev):
        self.pw._hide_preview()
        super().leaveEvent(ev)

    def segment_spans(self) -> list[tuple[str, int, int]]:
        """[(type, x0, x1)] pixel spans of the intro / recap / credits segments on the groove."""
        segs = getattr(self.pw, "segments", None) or []
        dur = self.maximum()
        if not segs or dur <= 0:
            return []
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        span = max(1, groove.width() - handle.width())
        x0 = groove.x() + handle.width() // 2
        out = []
        for sg in segs:
            a = x0 + QStyle.sliderPositionFromValue(0, dur, min(dur, int(sg["start"] * 1000)), span)
            b = x0 + QStyle.sliderPositionFromValue(0, dur, min(dur, int(sg["end"] * 1000)), span)
            if b > a:
                out.append((sg["type"], a, max(b, a + 2)))
        return out

    def paintEvent(self, ev):
        super().paintEvent(ev)
        spans = self.segment_spans()
        if not spans:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        y = self.height() // 2 + 5
        p.setPen(Qt.NoPen)
        for kind, a, b in spans:
            col = QColor(SEG_COLORS.get(kind, "#ffffff"))
            p.setBrush(col)
            p.drawRoundedRect(a, y, b - a, 3, 1.5, 1.5)
            p.drawRect(a, y - 9, 1, 12)          # chapter start tick
            p.drawRect(b - 1, y - 9, 1, 12)      # chapter end tick
        p.end()

    def segment_at(self, ms: int):
        for sg in getattr(self.pw, "segments", None) or []:
            if sg["start"] * 1000 <= ms < sg["end"] * 1000:
                return sg
        return None


class Thumbs:
    """Seek-bar preview pictures: one small frame per 5 s, made on demand by ffmpeg in a worker thread
    (always the latest wish first), kept in memory."""
    STEP = 5

    def __init__(self, video: Path, emit):
        self.video, self.emit = video, emit
        self.cache: dict[int, bytes] = {}
        self.want = None
        self.cond = threading.Condition()
        self.closed = False
        self.thread = None

    def bucket(self, sec: float) -> int:
        return int(max(0.0, sec) // self.STEP) * self.STEP

    def get(self, sec: float) -> bytes | None:
        b = self.bucket(sec)
        if b in self.cache:
            return self.cache[b]
        with self.cond:
            self.want = b
            self.cond.notify()
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        return None

    def _run(self):
        import subprocess
        try:
            ff = subsync._ffmpeg()
        except RuntimeError:
            return
        while True:
            with self.cond:
                while self.want is None and not self.closed:
                    self.cond.wait()
                if self.closed:
                    return
                b, self.want = self.want, None
            if b in self.cache:
                continue
            try:
                out = subprocess.run([ff, "-nostdin", "-v", "error", "-ss", str(b + self.STEP / 2), "-i",
                                      str(self.video), "-frames:v", "1", "-vf", "scale=208:-2", "-f", "image2pipe",
                                      "-c:v", "mjpeg", "-q:v", "6", "pipe:1"], capture_output=True, timeout=8,
                                     creationflags=subsync.NO_WINDOW).stdout
            except (OSError, subprocess.SubprocessError):
                out = b""
            if out:
                if len(self.cache) > 600:
                    self.cache.clear()
                self.cache[b] = out
                self.emit("thumb", b)

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify()


class LinePickDialog(QDialog):
    """Manual sync: 'which subtitle line was just spoken?'"""

    def __init__(self, parent, cues, now: float):
        super().__init__(parent)
        self.setWindowTitle("Manual subtitle sync")
        self.resize(560, 420)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Which line did you just hear? Pick it - the subtitles are moved so this line starts "
                           "when you pressed J.\nTip: mark one line near the start and one near the end to fix "
                           "slow drift too."))
        self.list = QListWidget()
        best, best_d = None, None
        for c in cues:
            it = QListWidgetItem(f"{fmt_time(int(c[0] * 1000))}   {c[2].replace(chr(10), ' / ')}")
            it.setData(Qt.UserRole, c)
            self.list.addItem(it)
            d = abs(c[0] - now)
            if best_d is None or d < best_d:
                best, best_d = it, d
        if best is not None:
            self.list.setCurrentItem(best)
            self.list.scrollToItem(best, QListWidget.PositionAtCenter)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        v.addWidget(self.list, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def chosen(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None


# ----------------------------------------------------------------------------- player window
class PlayerWindow(QWidget):
    def __init__(self, path: str, title: str = "", colors: dict | None = None, resume: float = 0.0,
                 on_watched=None, on_position=None, on_next=None, settings: dict | None = None,
                 save_settings=None, segments_loader=None, memory_file=None, source: str = ""):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.path = Path(path)                          # the file shown (maybe its 4K copy)
        self.src = Path(source) if source else self.path  # the episode's own file: choices, 4K copies
        self.colors = colors or theme.DARK
        self.on_watched, self.on_position, self.on_next = on_watched, on_position, on_next
        self.settings = settings if settings is not None else {}
        self.save_settings = save_settings or (lambda: None)
        if memory_file is None:
            from paths import DATA_DIR
            memory_file = DATA_DIR / "player.json"
        self.memory = PlayerMemory(memory_file)
        self.mem_file = self.memory.file(self.src)
        self.mem_show = self.memory.show(self.src)
        # intro / recap / credits times from AniSkip / IntroDB: segments_loader(duration_sec) -> [segments]
        self.segments_loader = segments_loader
        self.segments: list = []
        self._seg_result = None
        self._skipped: set = set()
        self.reported = False
        # subtitles
        self._ext_files: list[tuple[str, list]] = []     # (file name, cues)
        self._emb_cues: dict[int, list] = {}             # embedded text tracks read with ffmpeg
        self._emb_pending: set = set()
        self._emb_failed: set = set()
        self._meta: dict = {}                            # source -> per-line {style, sign} (songs/signs)
        self._sub_choice = None                          # "off" | "emb:N" | "file:NAME"
        self._applied = None
        self.base_cues: list = []                        # current subtitles, file times (before the delay)
        self._starts: list = []
        self.sub_delay = 0.0
        self._choice2 = "off"
        self.cues2: list = []
        self._starts2: list = []
        self._points: list = []                          # manual sync points (file time, spoken time)
        self._undo: list = []
        self._sync_stop = None
        self._sync_after_extract = None
        self._ab: list = []
        self._countdown = 0
        self._countdown_cancelled = False
        self._overlay = False
        self._window_geo = self.saveGeometry()
        self._last_mouse = QPoint(-1, -1)
        self._idle_since = time.monotonic()
        self._cursor_hidden = False
        self.style_ = {**STYLE_DEFAULT, **(self.settings.get("player_sub_style") or {})}
        self.booster = None
        self._muted = False
        self._pip = False
        self._pip_saved = None
        self._drag = None
        self.sharp = None                                # sharpen.SharpenItem while Sharpen / Anime4K is on
        pic = self.settings.get("player_picture") or ("sharpen" if self.settings.get("player_sharpen") else "normal")
        self._picture = pic if pic in ("normal", "sharpen", "anime4k") else "normal"
        self._a4k_level = self.settings.get("player_anime4k") or "balanced"
        self._a4k_now = ""                               # level running now (lower than chosen if the GPU is slow)
        self._sharp_note = False
        self.bridge = _Bridge()
        self.bridge.sig.connect(self._on_bridge)

        self.setWindowTitle(title or self.path.stem)
        self.resize(1100, 680)
        self.setStyleSheet(f"background: #000; color: {self.colors['text']};")

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)

        # video + subtitle overlay in a graphics scene (subtitles drawn by us: embedded and external alike)
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setStyleSheet("border: none; background: black;")
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.video = QGraphicsVideoItem()
        self.scene.addItem(self.video)
        self.player.setVideoOutput(self.video)
        self._embedded_text = ""
        self.video.videoSink().subtitleTextChanged.connect(self._embedded_sub)
        self.video.nativeSizeChanged.connect(self._native_size)
        self.sub = QGraphicsTextItem()
        self.sub.setZValue(2)
        self.scene.addItem(self.sub)
        self.sub2 = QGraphicsTextItem()
        self.sub2.setZValue(2)
        self.scene.addItem(self.sub2)
        for item in (self.sub, self.sub2):
            eff = QGraphicsDropShadowEffect()
            eff.setBlurRadius(8)
            eff.setOffset(0, 0)
            eff.setColor(Qt.black)
            item.setGraphicsEffect(eff)
        self.view.installEventFilter(self)
        self.view.viewport().installEventFilter(self)

        self._build_controls(on_next)
        self._build_overlays()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.controls)
        self._shortcuts(on_next)

        self.player.durationChanged.connect(self._duration)
        self.player.positionChanged.connect(self._position)
        self.player.tracksChanged.connect(self._tracks)
        import awake
        self._awake = awake.ScreenAwake()      # the screen stays on while the video plays (not when paused)
        self.player.playbackStateChanged.connect(self._state)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(lambda e, s: self._show_text(f"Cannot play this file: {s}"))
        self._resume = resume
        self._closing = False
        self._resume_tries = 0
        self._mouse_timer = QTimer(self)
        self._mouse_timer.setInterval(150)
        self._mouse_timer.timeout.connect(self._mouse_tick)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._remember_delay)
        self._cd_timer = QTimer(self)
        self._cd_timer.setInterval(1000)
        self._cd_timer.timeout.connect(self._countdown_tick)
        self.setMouseTracking(True)
        self.view.setMouseTracking(True)
        self.view.viewport().setMouseTracking(True)

        self._vol_save = QTimer(self)
        self._vol_save.setSingleShot(True)
        self._vol_save.timeout.connect(self.save_settings)
        self._apply_audio()
        self.player.setSource(QUrl.fromLocalFile(str(self.path)))
        self.player.play()
        self._fill_subs()
        self._initial_subtitles()
        if self.settings.get("player_stats"):     # stats stay on from one episode to the next
            self.settings["player_stats"] = False
            QTimer.singleShot(0, self.toggle_stats)

    # ------------------------------------------------------------------ building the window
    def _btn(self, ic, tip, fn, text=""):
        b = QToolButton()
        if ic:
            b.setIcon(theme.icon(ic, self.colors["text"], 18))
        if text:
            b.setText(text)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.clicked.connect(fn)
        return b

    def _build_controls(self, on_next):
        self.controls = QWidget(self)
        self.controls.setObjectName("controls")
        self.controls.setAttribute(Qt.WA_StyledBackground, True)
        self._controls_style(False)
        cv = QVBoxLayout(self.controls)
        cv.setContentsMargins(12, 6, 12, 8)
        row1 = QHBoxLayout()
        self.pos_label = QLabel("0:00")
        self.slider = SeekSlider(self)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.dur_label = QLabel("0:00")
        row1.addWidget(self.pos_label)
        row1.addWidget(self.slider, 1)
        row1.addWidget(self.dur_label)
        cv.addLayout(row1)
        from flow_layout import FlowLayout
        row2_w = QWidget()
        row2_w.setAttribute(Qt.WA_TranslucentBackground, True)
        row2 = FlowLayout(row2_w, spacing=6, vspacing=4)   # wraps to 2 lines in a small window
        self.play_btn = self._btn("pause", "Play / pause (Space)", self.toggle)
        row2.addWidget(self.play_btn)
        row2.addWidget(self._btn("prev", "Back 10 s (Left)", lambda: self.seek(-10)))
        row2.addWidget(self._btn("next", "Forward 10 s (Right)", lambda: self.seek(10)))
        self.jump = QPushButton("+85 s")
        self.jump.setToolTip("No intro times known for this episode: jump 85 s (S)")
        self.jump.clicked.connect(lambda: self.seek(85))
        row2.addWidget(self.jump)
        self.auto_skip = QCheckBox("Auto-skip intros")
        self.auto_skip.setToolTip("Skip intros and recaps by themselves when their times are known")
        self.auto_skip.setChecked(bool(self.settings.get("auto_skip_intro")))
        self.auto_skip.toggled.connect(self._auto_skip_changed)
        row2.addWidget(self.auto_skip)
        if on_next:
            nb = QPushButton("Next episode ▶")
            nb.setToolTip("Mark this one watched and play the next downloaded episode (N)")
            nb.clicked.connect(self.next_episode)
            row2.addWidget(nb)
        row2.addStretch()
        row2.addWidget(QLabel("Subtitles"))
        self.sub_combo = QComboBox()
        self.sub_combo.setMinimumWidth(170)
        self.sub_combo.activated.connect(self._sub_chosen)
        row2.addWidget(self.sub_combo)
        # subtitle timing: - [offset] + Sync
        row2.addWidget(self._btn("minus", "Subtitles 0.1 s earlier ( [ )   ·  Ctrl+[ = 1 s",
                                 lambda: self.nudge_delay(-0.1)))
        self.delay = QDoubleSpinBox()
        self.delay.setRange(-600, 600)
        self.delay.setDecimals(2)
        self.delay.setSingleStep(0.1)
        self.delay.setSuffix(" s")
        self.delay.setFixedWidth(82)
        self.delay.setToolTip("Subtitle delay: + = later, − = earlier. Remembered for this file and offered "
                              "for the next episode.")
        self.delay.valueChanged.connect(self._set_delay)
        row2.addWidget(self.delay)
        row2.addWidget(self._btn("add", "Subtitles 0.1 s later ( ] )   ·  Ctrl+] = 1 s", lambda: self.nudge_delay(0.1)))
        self.sync_btn = QToolButton()
        self.sync_btn.setText("Sync")
        self.sync_btn.setIcon(theme.icon("sync", self.colors["text"], 16))
        self.sync_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.sync_btn.setPopupMode(QToolButton.InstantPopup)
        self.sync_btn.setAutoRaise(True)
        self.sync_btn.setToolTip("Fix subtitle timing")
        m = QMenu(self.sync_btn)
        m.addAction("Auto-sync to the voices\tA", self.auto_sync)
        m.addAction("Manual: mark the line just spoken\tJ", self.mark_line)
        self.ref_menu = m.addMenu("Match timing to another subtitle track")
        self.ref_menu.setToolTip("When another track of this video is in sync (e.g. the English one), copy its "
                                 "timing - very reliable")
        self.ref_menu.aboutToShow.connect(self._fill_ref_menu)
        self.undo_action = m.addAction("Undo sync\tCtrl+Z", self.undo_sync)
        m.addAction("Reset delay to 0", lambda: self.delay.setValue(0))
        m.aboutToShow.connect(lambda: self.undo_action.setEnabled(bool(self._undo)))
        self.sync_btn.setMenu(m)
        row2.addWidget(self.sync_btn)
        row2.addWidget(QLabel("Audio"))
        self.audio_combo = QComboBox()
        self.audio_combo.setMinimumWidth(120)
        self.audio_combo.activated.connect(self._audio_chosen)
        row2.addWidget(self.audio_combo)
        self.speed = QComboBox()
        for s in ("0.5x", "0.75x", "1x", "1.25x", "1.5x", "1.75x", "2x"):
            self.speed.addItem(s)
        self.speed.setCurrentText("1x")
        self.speed.currentTextChanged.connect(lambda t: self.player.setPlaybackRate(float(t[:-1])))
        row2.addWidget(self.speed)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(min(100, int(self.settings.get("player_volume", 90))))
        self.vol.setFixedWidth(110)
        self.vol.setToolTip("Volume")
        self.vol.valueChanged.connect(self._volume_changed)
        self.mute_btn = self._btn("volume", "Mute (M)", self.toggle_mute)
        row2.addWidget(self.mute_btn)
        row2.addWidget(self.vol)
        self.more_btn = QToolButton()
        self.more_btn.setIcon(theme.icon("settings", self.colors["text"], 18))
        self.more_btn.setPopupMode(QToolButton.InstantPopup)
        self.more_btn.setAutoRaise(True)
        self.more_btn.setToolTip("Subtitle style, second subtitles, screenshot, more…")
        self.more_btn.setMenu(self._more_menu())
        row2.addWidget(self.more_btn)
        row2.addWidget(self._btn("", "Mini player - small window on top of everything, keeps playing (P)",
                                 self.toggle_pip, text="⧉"))
        row2.addWidget(self._btn("fullscreen", "Fullscreen (F / double-click)", self.toggle_fullscreen))
        cv.addWidget(row2_w)

    def _more_menu(self) -> QMenu:
        m = QMenu(self)
        st = m.addMenu("Subtitle style")
        st.addAction("Bigger\t=", lambda: self.sub_size(+2))
        st.addAction("Smaller\t-", lambda: self.sub_size(-2))
        st.addAction("Higher\tShift+Up", lambda: self.sub_pos(+2))
        st.addAction("Lower\tShift+Down", lambda: self.sub_pos(-2))
        st.addSeparator()
        grp = QActionGroup(st)
        for name, col in COLORS:
            a = st.addAction(name)
            a.setCheckable(True)
            a.setChecked(self.style_["color"].lower() == col)
            a.triggered.connect(lambda _=False, c=col: self._set_style(color=c))
            grp.addAction(a)
        st.addSeparator()
        self.box_action = st.addAction("Dark box behind the text")
        self.box_action.setCheckable(True)
        self.box_action.setChecked(bool(self.style_["box"]))
        self.box_action.toggled.connect(lambda on: self._set_style(box=on))
        st.addAction("Reset style", lambda: self._set_style(**STYLE_DEFAULT))
        self.second_menu = m.addMenu("Second subtitles (top)")
        self.second_menu.aboutToShow.connect(self._fill_second_menu)
        m.addSeparator()
        self.autoplay_action = m.addAction("Play next episode automatically")
        self.autoplay_action.setCheckable(True)
        self.autoplay_action.setChecked(self.settings.get("player_autoplay", True) is not False)
        self.autoplay_action.toggled.connect(self._autoplay_changed)
        self.norm_action = m.addAction("Even out the volume (loud music and bangs softer)")
        self.norm_action.setCheckable(True)
        self.norm_action.setChecked(bool(self.settings.get("player_normalize")))
        self.norm_action.toggled.connect(self._normalize_changed)
        pic = m.addMenu("Picture: sharpen / Anime4K upscale")
        grp = QActionGroup(pic)
        self.pic_actions: dict[str, QAction] = {}
        for key, label in (("normal", "Normal"), ("sharpen", "Sharpen (light, 720p and lower)"),
                           ("anime4k", "Anime4K upscale (live, up to 1080p)")):
            a = pic.addAction(label)
            a.setCheckable(True)
            grp.addAction(a)
            a.triggered.connect(lambda _=False, k=key: self.set_picture(k))
            self.pic_actions[key] = a
        self.pic_actions[self._picture].setChecked(True)
        lv = pic.addMenu("Anime4K level")
        grp2 = QActionGroup(lv)
        import anime4k
        self.level_actions: dict[str, QAction] = {}
        for key, label in anime4k.MODE_NAMES.items():
            a = lv.addAction(label)
            a.setCheckable(True)
            a.setChecked(key == self._a4k_level)
            grp2.addAction(a)
            a.triggered.connect(lambda _=False, k=key: self.set_anime4k_level(k))
            self.level_actions[key] = a
        pic.addSeparator()
        pic.addAction("E = switch on / off").setEnabled(False)
        pic.addAction("Show upscaling stats (frames upscaled live)\tI", self.toggle_stats)
        self.make4k_menu = pic.addMenu("Make a 4K copy of this episode")
        self.make4k_menu.addAction("…")
        self.make4k_menu.aboutToShow.connect(self._fill_make4k)
        pic.addAction("Compare: live upscaling vs a 4K file...", self.open_upscale_info)
        self.gpu_action = pic.addAction("")
        self.gpu_action.setEnabled(False)
        pic.addSeparator()
        self.hz_action = pic.addAction("")
        self.hz_action.setEnabled(False)
        self.hz_best_action = pic.addAction("", self.screen_best_hz)
        self.hz_auto_action = pic.addAction("Full screen: switch the screen to the Hz that fits the video "
                                            "(back after)")
        self.hz_auto_action.setCheckable(True)
        self.hz_auto_action.setChecked(bool(self.settings.get("player_auto_hz")))
        self.hz_auto_action.toggled.connect(self._auto_hz_toggled)
        pic.addSeparator()
        self.play4k_action = pic.addAction("Play the 4K copy when an episode has one (PC and phone)")
        self.play4k_action.setCheckable(True)
        self.play4k_action.setChecked(self.settings.get("play_4k", True))
        self.play4k_action.toggled.connect(self._play4k_toggled)
        pic.aboutToShow.connect(self._gpu_line)
        self.sharp_action = self.pic_actions["sharpen"]
        m.addAction("Mini player\tP", self.toggle_pip)
        self.top_action = m.addAction("Always on top\tT")
        self.top_action.setCheckable(True)
        self.top_action.toggled.connect(self._set_on_top)
        m.addAction("Screenshot\tShift+S", self.screenshot)
        m.addAction("A-B repeat\tB", self.ab_repeat)
        m.addSeparator()
        m.addAction("Keyboard shortcuts\tF1", self.toggle_help)
        return m

    def _build_overlays(self):
        self.skip_btn = QPushButton("Skip intro", self)
        self.skip_btn.setCursor(Qt.PointingHandCursor)
        self.skip_btn.setStyleSheet("QPushButton { background: rgba(20,20,20,0.85); color: white; border: 1px solid "
                                    "rgba(255,255,255,0.6); border-radius: 6px; padding: 10px 22px; font-size: 13pt; "
                                    "font-weight: 600; } QPushButton:hover { background: white; color: black; }")
        self.skip_btn.clicked.connect(self.skip_segment)
        self.skip_btn.hide()
        # message bar at the top of the video (sync result + Undo, countdown, offers)
        self.toast = QFrame(self)
        self.toast.setStyleSheet("QFrame { background: rgba(18,18,24,0.92); border: 1px solid rgba(255,255,255,0.25);"
                                 " border-radius: 8px; } QLabel { color: white; background: transparent; border: none;"
                                 " font-size: 11pt; } QPushButton { color: white; background: rgba(255,255,255,0.12);"
                                 " border: 1px solid rgba(255,255,255,0.35); border-radius: 5px; padding: 4px 12px; }"
                                 " QPushButton:hover { background: white; color: black; }")
        tl = QHBoxLayout(self.toast)
        tl.setContentsMargins(14, 8, 8, 8)
        self.toast_label = QLabel()
        tl.addWidget(self.toast_label, 1)
        self.toast_btns = [QPushButton(self.toast), QPushButton(self.toast)]
        self._toast_actions = [None, None]
        for i, b in enumerate(self.toast_btns):
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, i=i: self._toast_actions[i] and self._toast_actions[i]())
            tl.addWidget(b)
        close = QPushButton("✕", self.toast)
        close.setFixedWidth(30)
        close.clicked.connect(self.hide_toast)
        tl.addWidget(close)
        self.toast.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.hide_toast)
        # seek-bar preview (picture + time)
        self.preview = QFrame(self)
        self.preview.setStyleSheet("QFrame { background: rgba(10,10,14,0.92); border: 1px solid "
                                   "rgba(255,255,255,0.35); border-radius: 6px; } QLabel { border: none; "
                                   "background: transparent; color: white; font-weight: 600; }")
        pv = QVBoxLayout(self.preview)
        pv.setContentsMargins(4, 4, 4, 2)
        pv.setSpacing(2)
        self.preview_img = QLabel()
        self.preview_img.setFixedSize(208, 117)
        self.preview_img.setAlignment(Qt.AlignCenter)
        self.preview_time = QLabel("0:00")
        self.preview_time.setAlignment(Qt.AlignCenter)
        pv.addWidget(self.preview_img)
        pv.addWidget(self.preview_time)
        self.preview.hide()
        self._hover_ms = None
        self.thumbs = Thumbs(self.path, self.bridge.sig.emit)
        # mini player: buttons top-right + a thin progress line, shown while the mouse is over the window
        self.pip_bar = QFrame(self)
        self.pip_bar.setStyleSheet("QFrame { background: rgba(10,10,14,0.8); border-radius: 6px; } QToolButton { "
                                   "color: white; background: transparent; border: none; font-size: 13pt; padding: "
                                   "2px 6px; } QToolButton:hover { background: rgba(255,255,255,0.2); "
                                   "border-radius: 4px; }")
        pb = QHBoxLayout(self.pip_bar)
        pb.setContentsMargins(4, 2, 4, 2)
        pb.setSpacing(2)
        self.pip_buttons = {}
        for key, txt, tip, fn in (("play", "⏯", "Play / pause (click the video, Space)", self.toggle),
                                  ("full", "⤢", "Back to the full player (double-click, P)", self.toggle_pip),
                                  ("close", "✕", "Close", self.close)):
            b = QToolButton(self.pip_bar)
            b.setText(txt)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(fn)
            pb.addWidget(b)
            self.pip_buttons[key] = b
        self.pip_bar.hide()
        self.pip_grip = QSizeGrip(self)
        self.pip_grip.setFixedSize(18, 18)
        self.pip_grip.setStyleSheet("background: rgba(255,255,255,0.25); border-top-left-radius: 9px;")
        self.pip_grip.hide()
        self.pip_line = QFrame(self)
        self.pip_line.setStyleSheet(f"background: {self.colors['accent']};")
        self.pip_line.hide()
        self._pip_timer = QTimer(self)
        self._pip_timer.setInterval(200)
        self._pip_timer.timeout.connect(self._pip_tick)
        self.help = QLabel(self)
        self.help.setStyleSheet("background: rgba(10,10,14,0.92); color: white; border-radius: 10px; padding: 18px;"
                                " font-size: 10.5pt;")
        rows = "".join(f"<tr><td style='padding:2px 18px 2px 0'><b>{html.escape(k)}</b></td>"
                       f"<td>{html.escape(v)}</td></tr>" for k, v in KEYS)
        self.help.setText(f"<h3 style='margin:0 0 8px 0'>Keyboard shortcuts</h3><table>{rows}</table>"
                          "<p style='color:#aaa'>Press F1 or click to close</p>")
        self.help.hide()
        # upscaling stats (I): how much of the video the live picture really upscales
        self.stats = QLabel(self)
        self.stats.setTextFormat(Qt.RichText)
        self.stats.setStyleSheet("background: rgba(10,10,14,0.85); color: white; border-radius: 8px; padding: 10px 14px;"
                                 " font-size: 9.5pt; font-family: Consolas, 'Segoe UI';")
        self.stats.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.stats.hide()
        self._stats_samples: list[tuple] = []      # (time, received, shown) every 0.5 s, last ~10 s
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(500)
        self._stats_timer.timeout.connect(self._stats_tick)

    def _shortcuts(self, on_next):
        keys = [("Space", self.toggle), ("Left", lambda: self.seek(-10)), ("Right", lambda: self.seek(10)),
                ("Shift+Left", lambda: self.seek(-60)), ("Shift+Right", lambda: self.seek(60)),
                ("Up", lambda: self.nudge_volume(5)),
                ("Down", lambda: self.nudge_volume(-5)), ("F", self.toggle_fullscreen),
                ("Escape", self.escape), ("S", self.skip_segment),
                ("M", self.toggle_mute), ("Ctrl+N", lambda: self.norm_action.toggle()),
                ("[", lambda: self.nudge_delay(-0.1)), ("]", lambda: self.nudge_delay(0.1)),
                ("Ctrl+[", lambda: self.nudge_delay(-1)), ("Ctrl+]", lambda: self.nudge_delay(1)),
                ("A", self.auto_sync), ("J", self.mark_line), ("Ctrl+Z", self.undo_sync),
                ("V", self.toggle_subs), ("=", lambda: self.sub_size(+2)), ("+", lambda: self.sub_size(+2)),
                ("-", lambda: self.sub_size(-2)), ("Shift+Up", lambda: self.sub_pos(+2)),
                ("Shift+Down", lambda: self.sub_pos(-2)), ("Shift+S", self.screenshot), ("B", self.ab_repeat),
                ("T", lambda: self.top_action.toggle()), ("F1", self.toggle_help), ("?", self.toggle_help),
                ("P", self.toggle_pip), ("E", self.toggle_picture), ("I", self.toggle_stats)]
        if on_next:
            keys.append(("N", self.next_episode))
        for key, fn in keys:
            QShortcut(QKeySequence(key), self, activated=fn)

    def _controls_style(self, overlay: bool):
        if overlay:  # floating over the video in fullscreen: dark see-through bar
            self.controls.setStyleSheet("#controls { background: rgba(12,12,16,0.86); } QLabel, QCheckBox, "
                                        "QToolButton, QSlider { color: white; background: transparent; }")
        else:
            self.controls.setStyleSheet(f"background: {self.colors['side']};")

    # ------------------------------------------------------------------ playback
    def toggle(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def seek(self, sec: float):
        self.player.setPosition(max(0, min(self.player.duration(), self.player.position() + int(sec * 1000))))

    def _state(self, st):
        self._awake.set(st == QMediaPlayer.PlayingState)
        self.play_btn.setIcon(theme.icon("pause" if st == QMediaPlayer.PlayingState else "play",
                                         self.colors["text"], 18))

    def _media_status(self, st):
        if self._resume and st in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia):
            self._try_resume(self.player.position())
        if st == QMediaPlayer.EndOfMedia and self.on_next and self.autoplay_action.isChecked() \
                and not self._countdown_cancelled:
            self.start_countdown(5)

    # ------------------------------------------------------------------ volume (+ optional evening out)
    def _apply_audio(self):
        v = self.vol.value() / 100
        norm = self.norm_action.isChecked()
        if norm and self.booster is None:
            import audio_boost
            self.booster = audio_boost.Booster(self.player, self.audio, str(self.path), self)
        if self.booster is not None:
            self.booster.set(v, norm, self._muted)
        else:
            self.audio.setVolume(min(1.0, v))
            self.audio.setMuted(self._muted)
        self.mute_btn.setIcon(theme.icon("mute" if self._muted else "volume", self.colors["text"], 18))

    def _volume_changed(self, v: int):
        self._apply_audio()
        self.settings["player_volume"] = v
        self._vol_save.start(1500)

    def nudge_volume(self, d: int):
        self.vol.setValue(max(0, min(100, self.vol.value() + d)))
        if not (self._countdown > 0 or self._sync_stop is not None):
            self.show_toast(f"Volume {self.vol.value()}%", ms=1000)

    def toggle_mute(self):
        self._muted = not self._muted
        self._apply_audio()

    def _normalize_changed(self, on: bool):
        self.settings["player_normalize"] = on
        self.save_settings()
        self._apply_audio()
        self.show_toast("Volume evened out: loud parts are turned down (you can set the volume higher)" if on else
                        "Volume as recorded", ms=2500)

    # ------------------------------------------------------------------ intro / recap / credits
    def _load_segments(self, duration: float):
        if not self.segments_loader or self._seg_result is not None:
            return
        self._seg_result = []

        def work():
            try:
                self._seg_result = self.segments_loader(duration) or []
            except Exception:
                self._seg_result = []
        threading.Thread(target=work, daemon=True).start()

    def _auto_skip_changed(self, on: bool):
        self.settings["auto_skip_intro"] = on
        self.save_settings()

    def _autoplay_changed(self, on: bool):
        self.settings["player_autoplay"] = on
        self.save_settings()
        if not on:
            self.cancel_countdown()

    def _segment_now(self, t: float):
        import intros
        if not self.segments and self._seg_result:
            self.segments = self._seg_result
            self.jump.setVisible(False)
            self.slider.update()     # chapter marks
        seg = intros.at(self.segments, t)
        if seg is None:
            self.skip_btn.hide()
            return
        if seg["type"] == "credits":
            label = "Next episode ▶" if self.on_next else "Skip credits"
            key = ("credits", seg["start"])
            if self.on_next and self.autoplay_action.isChecked() and key not in self._skipped \
                    and not self._countdown_cancelled:
                self._skipped.add(key)
                self.start_countdown(10)
        else:
            label = {"intro": "Skip intro", "recap": "Skip recap"}[seg["type"]]
            key = (seg["type"], seg["start"])
            if self.auto_skip.isChecked() and key not in self._skipped:
                self._skipped.add(key)
                self.player.setPosition(int(seg["end"] * 1000))
                return
        self.skip_btn.setText(label)
        if self._pip and not self.frameGeometry().contains(QCursor.pos()):
            self.skip_btn.hide()   # mini player: only while the mouse is over it
            return
        self._place_overlays()
        self.skip_btn.show()
        self.skip_btn.raise_()

    def skip_segment(self):
        import intros
        seg = intros.at(self.segments, self.player.position() / 1000)
        if seg is None:
            self.seek(85)
        elif seg["type"] == "credits" and self.on_next:
            self.next_episode()
        else:
            self._skipped.add((seg["type"], seg["start"]))
            self.player.setPosition(int(seg["end"] * 1000))
        self.skip_btn.hide()

    # ------------------------------------------------------------------ next episode countdown
    def start_countdown(self, sec: int):
        if self._countdown > 0 or not self.on_next:
            return
        self._countdown = sec
        self._countdown_tick(first=True)
        self._cd_timer.start()

    def _countdown_tick(self, first=False):
        if not first:
            self._countdown -= 1
        if self._countdown <= 0:
            self._cd_timer.stop()
            self.next_episode()
            return
        self.show_toast(f"Next episode in {self._countdown} s", [("Play now", self.next_episode),
                                                                  ("Cancel", self.cancel_countdown)], ms=0)

    def cancel_countdown(self):
        if self._countdown > 0:
            self._countdown = 0
            self._countdown_cancelled = True
            self._cd_timer.stop()
            self.hide_toast()

    # ------------------------------------------------------------------ position
    def _duration(self, d: int):
        self.slider.setRange(0, d)
        self.dur_label.setText(fmt_time(d))
        if self._resume and d and self._resume * 1000 >= d * 0.95:
            self._resume = 0          # (almost) finished: start from the beginning

    def _try_resume(self, p: int) -> bool:
        """Jump to where you stopped. A seek sent before the file is ready is ignored by the FFmpeg backend,
        so it is repeated until the position really is there (or given up after a few tries)."""
        target = int(self._resume * 1000)
        if abs(p - target) < 5000:
            self._resume = 0
            return False
        if self.player.duration() <= 0 or self.player.mediaStatus() not in (
                QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia, QMediaPlayer.BufferingMedia):
            return True
        self._resume_tries += 1
        if self._resume_tries > 40:
            self._resume = 0
            return False
        if self._resume_tries == 1 or self._resume_tries % 5 == 0:
            self.player.setPosition(target)
        return True

    def _position(self, p: int):
        if self._resume and self._try_resume(p):
            return
        if len(self._ab) == 2 and p >= self._ab[1]:
            self.player.setPosition(self._ab[0])
            return
        if not self.slider.isSliderDown():
            self.slider.setValue(p)
        if self._pip:
            self._pip_progress()
        self.pos_label.setText(fmt_time(p))
        d = self.player.duration()
        if d > 60_000 and not self.reported and p >= d * WATCHED_FRACTION:
            self.reported = True
            if self.on_watched:
                self.on_watched()
        if self.on_position and p % 5000 < 300 and not self._closing:  # about every 5 s
            self.on_position(p / 1000, d / 1000)
        self._update_sub(p / 1000)
        if d > 0:
            self._load_segments(d / 1000)
            self._segment_now(p / 1000)

    # ------------------------------------------------------------------ tracks
    def _tracks(self):
        self.audio_combo.clear()
        tracks = self.player.audioTracks()
        for i, md in enumerate(tracks):
            self.audio_combo.addItem(_track_name(md, f"Audio {i + 1}"))
        want = self.mem_file.get("audio")
        if want is None and self.mem_show.get("audio_lang") and len(tracks) > 1:
            want = next((i for i, md in enumerate(tracks) if _lang(md) == self.mem_show["audio_lang"]), None)
        if isinstance(want, int) and 0 <= want < len(tracks) and want != self.player.activeAudioTrack():
            self.player.setActiveAudioTrack(want)
        self.audio_combo.setCurrentIndex(max(0, self.player.activeAudioTrack()))
        if self._sub_choice is None:
            self._sub_choice = self._default_choice()
        self._fill_subs()

    def _audio_chosen(self, i: int):
        self.player.setActiveAudioTrack(i)
        tracks = self.player.audioTracks()
        self.memory.remember(self.src, audio=i)
        if 0 <= i < len(tracks) and _lang(tracks[i]):
            self.memory.remember_show(self.src, audio_lang=_lang(tracks[i]))

    # ------------------------------------------------------------------ choosing subtitles
    def _initial_subtitles(self):
        files = find_subtitle_files(self.path)  # same-name files next to the video (and the episode, for a 4K copy)
        if self.src != self.path:
            files += [f for f in find_subtitle_files(self.src)
                      if Path(f).name[len(self.src.stem):] not in {Path(g).name[len(self.path.stem):] for g in files}]
        for f in files:
            self.load_subtitle_file(f, select=False)
        want = self.mem_file.get("sub")
        if want:
            self._sub_choice = want
        elif self._ext_files:
            self._sub_choice = self._default_choice()
        if "delay" in self.mem_file:
            self.delay.blockSignals(True)
            self.delay.setValue(float(self.mem_file["delay"]))
            self.delay.blockSignals(False)
            self.sub_delay = float(self.mem_file["delay"])
        self._fill_subs()
        last = float(self.mem_show.get("delay") or 0)
        if "delay" not in self.mem_file and abs(last) >= 0.05 and not self._sub_choice_is_synced():
            self.show_toast(f"The last episode of this show had subtitles moved {last:+.2f} s.",
                            [("Use it here", lambda: self.delay.setValue(last))], ms=12000)

    def _sub_choice_is_synced(self) -> bool:
        return bool(self._sub_choice and ".synced." in self._sub_choice.lower())

    def _default_choice(self):
        """Remembered language for this show first, synced copies first, then any file, then embedded."""
        names = [n for n, _ in self._ext_files]
        lang = self.mem_show.get("sub_lang")
        order = sorted(names, key=lambda n: (bool(lang) and sub_lang(n, self.path) != lang,
                                             ".synced." not in n.lower()))
        if self.mem_show.get("sub_kind") == "emb" and lang:
            for i, md in enumerate(self.player.subtitleTracks()):
                if _lang(md) == lang:
                    return f"emb:{i}"
        if order:
            return f"file:{order[0]}"
        if self.mem_show.get("sub_kind") == "off":
            return "off"
        return "emb:0" if self.player.subtitleTracks() else None

    def _fill_subs(self):
        """Rebuild the subtitle menu, keeping the current choice. Item data: "off", "emb:N", "file:NAME", "add"."""
        choice = self._sub_choice
        self.sub_combo.blockSignals(True)
        self.sub_combo.clear()
        self.sub_combo.addItem("Off", "off")
        for i, md in enumerate(self.player.subtitleTracks()):
            self.sub_combo.addItem(_track_name(md, f"Track {i + 1}"), f"emb:{i}")
        for name, cues in self._ext_files:
            self.sub_combo.addItem(("Synced: " if ".synced." in name.lower() else "File: ") + name, f"file:{name}")
        self.sub_combo.addItem("Add subtitle file…", "add")
        self.sub_combo.addItem("Search online (Wizdom / OpenSubtitles)…", "online")
        self.sub_combo.blockSignals(False)
        idx = self.sub_combo.findData(choice) if choice else 0
        if idx >= 0 and choice != self._applied:
            self.sub_combo.setCurrentIndex(idx)
            self._apply_choice(self.sub_combo.itemData(idx))
        elif idx >= 0:
            self.sub_combo.setCurrentIndex(idx)

    def _sub_chosen(self, idx: int):
        """The user picked an entry in the subtitle menu."""
        data = self.sub_combo.itemData(idx) or "off"
        kind, _, val = data.partition(":")
        if kind == "online":
            from subtitle_dialog import SubtitleSearchDialog
            self.player.pause()
            d = SubtitleSearchDialog(self, self.path, self.settings, self.save_settings,
                                     lambda p: self.load_subtitle_file(Path(p), select=True))
            d.exec()
            self._fill_subs()
            self.player.play()
            return
        if kind == "add":
            f, _ = QFileDialog.getOpenFileName(self, "Add subtitles", str(self.path.parent),
                                               "Subtitles (*.srt *.vtt *.ass *.ssa)")
            if f:
                self.load_subtitle_file(Path(f), select=True)
            else:
                self._fill_subs()
            return
        self._apply_choice(data)
        self._remember_choice()

    def _remember_choice(self):
        data = self._sub_choice or "off"
        kind, _, val = data.partition(":")
        self.memory.remember(self.src, sub=data)
        if kind == "file":
            self.memory.remember_show(self.src, sub_kind="file", sub_lang=sub_lang(val, self.src))
        elif kind == "emb":
            tracks = self.player.subtitleTracks()
            lang = _lang(tracks[int(val)]) if int(val) < len(tracks) else ""
            self.memory.remember_show(self.src, sub_kind="emb", sub_lang=lang)
        else:
            self.memory.remember_show(self.src, sub_kind="off")

    def _apply_choice(self, data: str):
        data = data or "off"
        kind, _, val = data.partition(":")
        if data != self._sub_choice:
            self._points = []
        self._sub_choice = self._applied = data
        self._set_cues([])
        if kind == "emb":
            i = int(val)
            self.player.setActiveSubtitleTrack(i)
            if i in self._emb_cues:
                self._set_cues(self._emb_cues[i])
            else:
                self._extract_track(i, "main")
        else:
            self.player.setActiveSubtitleTrack(-1)
            if kind == "file":
                self._set_cues(dict(self._ext_files).get(val, []))
        self._shown = None
        self._update_sub(self.player.position() / 1000)

    def _set_cues(self, cues):
        self.base_cues = list(cues)
        self._starts = [c[0] for c in self.base_cues]

    def load_subtitle_file(self, path: Path, select: bool = True):
        meta: list = []
        try:
            cues = subsync.parse_file(path, meta)
            self._meta[f"file:{path.name}"] = meta
        except OSError as e:
            self.show_toast(f"Could not read {path.name}: {e}")
            return
        self._add_file(path.name, cues)
        if select:
            self._sub_choice = f"file:{path.name}"
            self._applied = None
            self._fill_subs()
            self._remember_choice()

    def _add_file(self, name: str, cues):
        self._ext_files = [x for x in self._ext_files if x[0] != name] + [(name, cues)]
        if self._sub_choice == f"file:{name}":
            self._applied = None
        self._fill_subs()

    def toggle_subs(self):
        if self._sub_choice and self._sub_choice != "off":
            self._prev_choice = self._sub_choice
            self._apply_choice("off")
        else:
            self._apply_choice(getattr(self, "_prev_choice", None) or self._default_choice() or "off")
        self.sub_combo.setCurrentIndex(max(0, self.sub_combo.findData(self._sub_choice)))

    # ------------------------------------------------------------------ embedded text tracks via ffmpeg
    def _extract_track(self, i: int, purpose: str):
        if i in self._emb_failed or i in self._emb_pending:
            return
        self._emb_pending.add(i)
        stop = threading.Event()
        self._extract_stop = stop

        def work():
            try:
                meta: list = []
                cues = subsync.extract_track(self.path, i, stop, meta)
                self._meta[f"emb:{i}"] = meta
                self.bridge.sig.emit("emb", (i, cues, None))
            except Exception as e:  # picture subtitles, ffmpeg missing, closed
                self.bridge.sig.emit("emb", (i, None, e))
        threading.Thread(target=work, daemon=True).start()

    def _hover_seek(self, ms: int, gpos: QPoint):
        self._hover_ms = ms
        sg = self.slider.segment_at(ms)
        self.preview_time.setText(fmt_time(ms) + ("  ·  " + SEG_NAMES.get(sg["type"], "") if sg else ""))
        data = self.thumbs.get(ms / 1000)
        if data:
            self._set_preview(data)
        elif self.thumbs.bucket(ms / 1000) != getattr(self, "_preview_bucket", None):
            self.preview_img.setText("…")
        local = self.mapFromGlobal(gpos)
        top = self.slider.mapTo(self, QPoint(0, 0)).y()
        self.preview.adjustSize()
        x = max(4, min(self.width() - self.preview.width() - 4, local.x() - self.preview.width() // 2))
        self.preview.move(x, top - self.preview.height() - 8)
        self.preview.show()
        self.preview.raise_()

    def _set_preview(self, data: bytes):
        from PySide6.QtGui import QPixmap
        pm = QPixmap()
        if pm.loadFromData(data):
            self.preview_img.setPixmap(pm.scaled(self.preview_img.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self._preview_bucket = self.thumbs.bucket(self._hover_ms / 1000) if self._hover_ms is not None else None

    def _hide_preview(self):
        self.preview.hide()
        self._hover_ms = None

    def _on_bridge(self, kind: str, payload):
        if kind == "thumb":
            if self._hover_ms is not None and self.preview.isVisible() and \
                    self.thumbs.bucket(self._hover_ms / 1000) == payload:
                self._set_preview(self.thumbs.cache[payload])
            return
        if kind == "emb":
            i, cues, err = payload
            self._emb_pending.discard(i)
            if err is not None or not cues:
                self._emb_failed.add(i)
                if self._sync_after_extract == i:
                    self._sync_after_extract = None
                    self.show_toast("This subtitle track is a picture track (or unreadable): it cannot be synced "
                                    "automatically. Use the delay buttons or a subtitle file.")
                return
            self._emb_cues[i] = cues
            if self._sub_choice == f"emb:{i}":
                self._set_cues(cues)
            if self._choice2 == f"emb:{i}":
                self._set_cues2(cues)
            if self._sync_after_extract == i:
                self._sync_after_extract = None
                self.auto_sync()
        elif kind == "sync-progress":
            frac, text = payload
            if self._sync_stop is not None:
                self.show_toast(f"Syncing subtitles… {int(frac * 100)}%  ({text})",
                                [("Cancel", self.cancel_sync)], ms=0)
        elif kind == "sync-done":
            self._sync_done(*payload)

    # ------------------------------------------------------------------ subtitle delay
    def nudge_delay(self, d: float):
        self.delay.setValue(round(self.delay.value() + d, 2))
        self._flash_delay()

    def _flash_delay(self):
        if not (self._countdown > 0 or self._sync_stop is not None):
            self.show_toast(f"Subtitle delay {self.sub_delay:+.2f} s", ms=1200)

    def _set_delay(self, v: float):
        self.sub_delay = v
        self._shown = None
        self._update_sub(self.player.position() / 1000)
        self._save_timer.start(800)

    def _remember_delay(self):
        self.memory.remember(self.src, delay=round(self.sub_delay, 2))
        self.memory.remember_show(self.src, delay=round(self.sub_delay, 2))

    # ------------------------------------------------------------------ automatic sync
    def _sources(self, exclude: str | None = None) -> list[tuple[str, str]]:
        """(label, source) of every subtitle source except `exclude`."""
        out = [(_track_name(md, f"Track {i + 1}"), f"emb:{i}") for i, md in enumerate(self.player.subtitleTracks())
               if i not in self._emb_failed]
        out += [(n, f"file:{n}") for n, _ in self._ext_files]
        return [x for x in out if x[1] != exclude]

    def _fill_ref_menu(self):
        self.ref_menu.clear()
        opts = self._sources(self._sub_choice)
        if not opts:
            a = self.ref_menu.addAction("(no other subtitles)")
            a.setEnabled(False)
        for label, src in opts:
            self.ref_menu.addAction(label, lambda s=src: self.auto_sync(reference=s))

    def _cues_of(self, src: str):
        kind, _, val = src.partition(":")
        if kind == "file":
            return dict(self._ext_files).get(val)
        return self._emb_cues.get(int(val)) if kind == "emb" else None

    def auto_sync(self, reference: str | None = None):
        """A: fit the subtitles to the voices (two independent hearings), then cross-check against another
        embedded text track if there is one. With `reference`: copy the timing of that subtitle track."""
        if self._sync_stop is not None:
            self.show_toast("Sync is already running…", ms=2000)
            return
        kind, _, val = (self._sub_choice or "off").partition(":")
        if kind == "emb" and int(val) not in self._emb_cues:
            if int(val) in self._emb_failed:
                self.show_toast("This subtitle track is a picture track: it cannot be synced automatically.")
                return
            self._sync_after_extract = int(val)
            self._extract_track(int(val), "sync")
            self.show_toast("Reading the subtitle track… sync starts right after.", ms=0)
            return
        if kind not in ("emb", "file") or not self.base_cues:
            self.show_toast("Choose subtitles first (a file or a text track), then press A again.")
            return
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.show_toast("Automatic sync needs the numpy package, which is missing in this copy.")
            return
        cues = subsync.shift(self.base_cues, 1.0, self.sub_delay)
        weights = subsync.dialogue_weights(self.base_cues, self._meta.get(self._sub_choice))
        source = self._sub_choice
        stop = threading.Event()
        self._sync_stop = stop
        audio_i = max(0, self.player.activeAudioTrack())
        dur = self.player.duration() / 1000
        names = dict((src, label) for label, src in self._sources())
        known = {src: self._cues_of(src) for src in names}
        if reference:
            checks = [reference]
        else:  # other embedded text tracks are usually in sync with their own video: use them as a check
            checks = [src for src in names if src.startswith("emb:")][:1]
        self.show_toast("Syncing subtitles… 0%", [("Cancel", self.cancel_sync)], ms=0)
        emit = self.bridge.sig.emit

        def ref_cues(src):
            if known.get(src):
                return known[src]
            meta: list = []
            c = subsync.extract_track(self.path, int(src[4:]), stop, meta)
            emit("emb", (int(src[4:]), c, None))
            return c

        def work():
            try:
                if reference:
                    r = subsync.align_to_reference(cues, ref_cues(reference), dur, weights,
                                                   lambda f, t: emit("sync-progress", (f, "Matching the lines")))
                    r["checked"] = f"timing copied from {names.get(reference, reference)}"
                else:
                    r = subsync.sync_file(self.path, cues, audio_i, dur,
                                          lambda f, t: emit("sync-progress", (f * 0.9, t)), stop, weights)
                    for src in checks:
                        try:
                            rr = subsync.align_to_reference(cues, ref_cues(src), dur, weights)
                        except Exception:
                            continue
                        name = names.get(src, src)
                        if subsync._agree(r["cues"], rr["cues"]) < 0.25:
                            r["confidence"] = max(r["confidence"], 0.9)
                            r["checked"] = f"agrees with the {name} track ✓"
                        elif r["confidence"] < 0.5 and rr["confidence"] >= 0.6:
                            rr["checked"] = f"voices unclear - timing copied from the {name} track"
                            r = rr
                        else:
                            r["checked"] = f"the {name} track has another timing (kept the voices)"
                emit("sync-done", (source, cues, r, None))
            except Exception as e:
                emit("sync-done", (source, cues, None, e))
        threading.Thread(target=work, daemon=True).start()

    def cancel_sync(self):
        if self._sync_stop is not None:
            self._sync_stop.set()

    def _sync_done(self, source, cues, r, err):
        self._sync_stop = None
        if err is not None:
            self.show_toast("Sync cancelled." if isinstance(err, InterruptedError) else f"Sync failed: {err}")
            return
        if source != self._sub_choice:
            self.show_toast("Subtitles were changed while syncing - nothing applied.")
            return
        unchanged = abs(r["a"] - 1) < 1e-6 and not r["splits"] and \
            max(abs(n[0] - o[0]) for n, o in zip(r["cues"], cues)) < 0.15
        if unchanged:
            self.show_toast("These subtitles already match the voices.")
            return
        if r["after"] <= r["before"] + 0.005:
            self.show_toast("Could not find a better timing for these subtitles (they may be for another "
                            "version). Try the manual sync (J).")
            return
        sure = "" if r["confidence"] >= 0.35 else "  (not sure - check a few lines, Undo if worse)"
        extra = f" · {r['checked']}" if r.get("checked") else (" · both hearings agree ✓" if r.get("agree") else "")
        self._last_sync = r
        self._apply_synced(source, r["cues"], f"Subtitles synced: {r['text']}{extra}{sure}")

    def _apply_synced(self, source: str, cues, message: str):
        """Save the fixed subtitles next to the video, switch to them, offer Undo."""
        kind, _, val = source.partition(":")
        target = subsync.synced_name(self.path, source if kind == "emb" else val)
        old = target.read_bytes() if target.exists() else None
        try:
            subsync.write_srt(cues, target)
        except OSError as e:  # read-only folder: keep it in memory only
            self.show_toast(f"Could not save {target.name}: {e}")
            return
        self._undo.append({"choice": source, "delay": self.sub_delay, "file": target, "old": old})
        self._sub_choice, self._applied = f"file:{target.name}", None
        self._add_file(target.name, subsync.parse_file(target))
        self.delay.blockSignals(True)
        self.delay.setValue(0)
        self.delay.blockSignals(False)
        self.sub_delay = 0.0
        self._remember_delay()
        self._remember_choice()
        self._points = []
        self.show_toast(message, [("Undo", self.undo_sync)], ms=15000)

    def undo_sync(self):
        if not self._undo:
            self.show_toast("Nothing to undo.", ms=2000)
            return
        u = self._undo.pop()
        target = u["file"]
        try:
            if u["old"] is not None:
                target.write_bytes(u["old"])
                self._add_file(target.name, subsync.parse_file(target))
            else:
                target.unlink(missing_ok=True)
                self._ext_files = [x for x in self._ext_files if x[0] != target.name]
        except OSError:
            pass
        self._sub_choice, self._applied = u["choice"], None
        self._fill_subs()
        self.delay.setValue(u["delay"])
        self._remember_choice()
        self._remember_delay()
        self.show_toast("Sync undone.", ms=2500)

    # ------------------------------------------------------------------ manual sync
    def mark_line(self, pick=None):
        """J: the user just heard a line. Pick which one -> 1 point = shift, 2+ points = speed + shift."""
        if not self.base_cues:
            self.show_toast("Choose subtitles first (a file or a text track).")
            return
        spoken = max(0.0, self.player.position() / 1000 - REACTION)
        was_playing = self.player.playbackState() == QMediaPlayer.PlayingState
        self.player.pause()
        if pick is None:
            near = [c for c in self.base_cues if abs(c[0] + self.sub_delay - spoken) < 180]
            d = LinePickDialog(self, near or self.base_cues, spoken - self.sub_delay)
            cue = d.chosen() if d.exec() == QDialog.Accepted else None
        else:
            cue = pick(self.base_cues, spoken)
        if was_playing:
            self.player.play()
        if not cue:
            return
        self._points = [p for p in self._points if abs(p[0] - cue[0]) > 1] + [(cue[0], spoken)]
        a, b = subsync.fit_points(self._points)
        if abs(a - 1.0) < 1e-4:
            self.delay.setValue(round(b, 2))
            self.show_toast(f"Subtitles moved {b:+.2f} s. If they drift later on, mark another line near the end "
                            "(J).", ms=9000)
            return
        new = subsync.shift(self.base_cues, a, b)
        self._apply_synced(self._sub_choice, new, f"Subtitles fitted to your {len(self._points)} lines: "
                                                  f"speed ×{a:.4f}, shifted {b:+.2f} s")

    # ------------------------------------------------------------------ second subtitles
    def _fill_second_menu(self):
        m = self.second_menu
        m.clear()
        opts = [("Off", "off")] + [(_track_name(md, f"Track {i + 1}"), f"emb:{i}")
                                   for i, md in enumerate(self.player.subtitleTracks())] + \
            [(n, f"file:{n}") for n, _ in self._ext_files]
        for label, data in opts:
            a = m.addAction(label)
            a.setCheckable(True)
            a.setChecked(data == self._choice2)
            a.triggered.connect(lambda _=False, d=data: self.set_second(d))

    def set_second(self, data: str):
        self._choice2 = data
        kind, _, val = data.partition(":")
        self._set_cues2([])
        if kind == "file":
            self._set_cues2(dict(self._ext_files).get(val, []))
        elif kind == "emb":
            if int(val) in self._emb_cues:
                self._set_cues2(self._emb_cues[int(val)])
            else:
                self._extract_track(int(val), "second")
        self._shown2 = None
        self._update_sub(self.player.position() / 1000)

    def _set_cues2(self, cues):
        self.cues2 = list(cues)
        self._starts2 = [c[0] for c in self.cues2]

    # ------------------------------------------------------------------ drawing subtitles
    def _embedded_sub(self, text: str):
        self._embedded_text = text or ""
        self._update_sub(self.player.position() / 1000)

    @staticmethod
    def _text_at(cues, starts, t: float) -> str:
        i = bisect.bisect_right(starts, t)
        lines = [c[2] for c in cues[max(0, i - 30):i] if c[1] >= t]
        return "\n".join(dict.fromkeys(lines))

    def _update_sub(self, t: float):
        if self.base_cues:
            text = self._text_at(self.base_cues, self._starts, t - self.sub_delay)
        elif (self._sub_choice or "").startswith("emb:"):
            text = self._embedded_text  # until the track is read (or picture subtitles)
        else:
            text = ""
        if text != getattr(self, "_shown", None):
            self._shown = text
            self.sub.setHtml(self._sub_html(text, 1.0))
            self._layout_sub()
        text2 = self._text_at(self.cues2, self._starts2, t) if self.cues2 else ""
        if text2 != getattr(self, "_shown2", None):
            self._shown2 = text2
            self.sub2.setHtml(self._sub_html(text2, 0.8))
            self._layout_sub()

    def _sub_px(self, scale: float) -> int:
        h = max(200, self.view.viewport().height())
        return max(12, int(self.style_["size"] * scale * max(1.0, h / 720)))

    def _sub_html(self, text: str, scale: float) -> str:
        if not text:
            return ""
        rtl = any("֐" <= ch <= "ۿ" for ch in text)
        body = html.escape(text).replace("\n", "<br>")
        if self.style_.get("box"):
            body = f"<span style='background-color: rgba(0,0,0,170);'>&nbsp;{body}&nbsp;</span>"
        return (f"<div dir='{'rtl' if rtl else 'ltr'}' align='center' style='color:{self.style_['color']}; "
                f"font-size:{self._sub_px(scale)}px; font-weight:600;'>{body}</div>")

    def _set_style(self, **kw):
        self.style_.update(kw)
        self.settings["player_sub_style"] = dict(self.style_)
        self.save_settings()
        self.box_action.setChecked(bool(self.style_["box"]))
        self._shown = self._shown2 = None
        self._update_sub(self.player.position() / 1000)

    def sub_size(self, d: int):
        self._set_style(size=max(12, min(72, self.style_["size"] + d)))
        self.show_toast(f"Subtitle size {self.style_['size']}", ms=1000)

    def sub_pos(self, d: int):
        self._set_style(pos=max(0, min(60, self.style_["pos"] + d)))

    # ------------------------------------------------------------------ layout / window
    def _layout(self):
        r = self.view.viewport().rect()
        self.scene.setSceneRect(0, 0, r.width(), r.height())
        self.video.setSize(QSizeF(r.width(), r.height()))
        if self.sharp is not None:
            self.sharp.set_size(r.width(), r.height())
        self._shown = self._shown2 = None  # font size follows the window height
        self._update_sub(self.player.position() / 1000)
        self._layout_sub()
        self._place_overlays()

    def _layout_sub(self):
        r = self.view.viewport().rect()
        self.sub.setTextWidth(r.width() * 0.9)
        h = self.sub.boundingRect().height()
        lift = self.controls.height() if self._overlay and self.controls.isVisible() else 0
        self.sub.setPos(r.width() * 0.05, r.height() - h - max(20, r.height() * self.style_["pos"] / 100) - lift)
        self.sub2.setTextWidth(r.width() * 0.9)
        self.sub2.setPos(r.width() * 0.05, max(10, r.height() * 0.04))

    def _place_overlays(self):
        if not hasattr(self, "help"):
            return
        r = self.view.geometry()
        bottom = r.bottom()
        if self._overlay:   # full screen: always above where the bar comes up, shown or not (the button
            bottom -= self._bar_h()   # must not jump away while you reach for it)
        self.skip_btn.setStyleSheet(self.skip_btn.styleSheet().replace("padding: 10px 22px; font-size: 13pt",
                                                                        "padding: 4px 10px; font-size: 9pt")
                                    if self._pip else
                                    self.skip_btn.styleSheet().replace("padding: 4px 10px; font-size: 9pt",
                                                                       "padding: 10px 22px; font-size: 13pt"))
        self.skip_btn.adjustSize()
        if self._pip:
            self.skip_btn.move(r.right() - self.skip_btn.width() - 8, r.bottom() - self.skip_btn.height() - 12)
        else:
            self.skip_btn.move(r.right() - self.skip_btn.width() - 28, bottom - self.skip_btn.height() - 70)
        if self.toast.isVisible():
            self.toast.adjustSize()
            w = min(max(self.toast.sizeHint().width(), 320), int(r.width() * 0.9))
            self.toast.resize(w, self.toast.sizeHint().height())
            self.toast.move(r.x() + (r.width() - w) // 2, r.y() + 18)
            self.toast.raise_()
        if self.stats.isVisible():
            self.stats.move(r.x() + 14, r.y() + (70 if self.toast.isVisible() else 14))
            self.stats.raise_()
        if self.help.isVisible():
            self.help.adjustSize()
            self.help.move(r.x() + (r.width() - self.help.width()) // 2, r.y() + (r.height() - self.help.height()) // 2)
            self.help.raise_()
        if self._pip:
            self.pip_bar.adjustSize()
            self.pip_bar.move(self.width() - self.pip_bar.width() - 6, 6)
            self.pip_grip.move(self.width() - self.pip_grip.width(), self.height() - self.pip_grip.height())
            self._pip_progress()
            for w in (self.pip_bar, self.pip_grip, self.pip_line):
                w.raise_()
        if self._overlay:
            ch = self._bar_h()
            self.controls.setGeometry(0, self.height() - ch, self.width(), ch)
            self.controls.raise_()

    def _bar_h(self) -> int:
        """Height of the control bar at this window width (its buttons wrap to 2 lines when narrow)."""
        h = self.controls.heightForWidth(self.width()) if self.controls.hasHeightForWidth() else -1
        return h if h > 0 else self.controls.sizeHint().height()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._resized_at = time.monotonic()
        self._place_overlays()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Resize:
            QTimer.singleShot(0, self._layout)
        elif t == QEvent.MouseButtonDblClick:
            self._drag = None
            self.toggle_pip() if self._pip else self.toggle_fullscreen()
            return True
        elif self._pip and t == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            self._drag = [ev.globalPosition().toPoint(), self.pos(), False]
            return True
        elif self._pip and t == QEvent.MouseMove and self._drag:
            delta = ev.globalPosition().toPoint() - self._drag[0]
            if self._drag[2] or delta.manhattanLength() > 4:
                self._drag[2] = True
                self.move(self._drag[1] + delta)
            return True
        elif self._pip and t == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton and self._drag:
            moved, self._drag = self._drag[2], None
            if not moved:
                self.toggle()           # a click (not a drag) = play / pause, as in the big window
            return True
        elif t == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            if self.help.isVisible():
                self.help.hide()
            else:
                self.toggle()
            return True
        elif t == QEvent.MouseMove and self._overlay:
            self._mouse_tick()
        elif t == QEvent.Wheel:
            self.nudge_volume(5 if ev.angleDelta().y() > 0 else -5)
            return True
        return super().eventFilter(obj, ev)

    # ------------------------------------------------------------------ fullscreen: floating controls
    def toggle_fullscreen(self):
        if self._pip:
            self.exit_pip()
        if self.is_full():
            self.exit_fullscreen()
        else:
            self.enter_fullscreen()

    def is_full(self) -> bool:
        return self._overlay or self.isFullScreen()

    def _fill_screen(self):
        """Full screen on Windows is awake.fill_screen (Qt's own lets the graphics driver take the screen over: black)."""
        import awake
        self._full_saved = None
        if QApplication.platformName() == "windows":
            self._full_saved = awake.fill_screen(int(self.winId()))
        if self._full_saved is None:
            self.showFullScreen()

    def enter_fullscreen(self):
        if self._overlay:
            return
        if self._pip:
            self.exit_pip()
        if not hasattr(self, "_was_max_given"):
            self._was_max = self.isMaximized()
        self._window_geo = self.saveGeometry()      # (with the border Qt takes the full screen for the window's size)
        self.layout().removeWidget(self.controls)
        self._overlay = True
        self._controls_style(True)
        self._fill_screen()
        QTimer.singleShot(300, self._match_hz)
        self._last_mouse = QCursor.pos()
        self._idle_since = time.monotonic()
        self._hide_controls()
        self._mouse_timer.start()
        QTimer.singleShot(0, self._layout)

    def exit_fullscreen(self):
        if not self._overlay and not self.isFullScreen():
            return
        self._mouse_timer.stop()
        self._overlay = False
        self._hz_restore()
        self._set_cursor(True)
        self._controls_style(False)
        self.layout().addWidget(self.controls)
        self.controls.show()
        saved, self._full_saved = getattr(self, "_full_saved", None), None
        was_max = getattr(self, "_was_max", False)
        if saved:
            import awake
            awake.restore_window(int(self.winId()), saved)
            if was_max and not self.isMaximized():
                self.showMaximized()
        elif self.isFullScreen():
            self.showMaximized() if was_max else self.showNormal()
        self.__dict__.pop("_was_max_given", None)
        QTimer.singleShot(0, self._layout)

    def _refill_screen(self):
        """Qt built the window anew while it was full screen: it fills the screen again (and still knows its old place)."""
        saved = getattr(self, "_full_saved", None)
        if self._overlay and saved:
            import awake
            awake.fill_screen(int(self.winId()))
            self._full_saved = saved

    def escape(self):
        if self.help.isVisible():
            self.help.hide()
        elif self._pip:
            self.exit_pip()
        elif self._overlay or self.isFullScreen():
            self.exit_fullscreen()

    def _reveal_zone(self) -> int:
        return max(110, self._bar_h() + 40)

    def _busy(self) -> bool:
        """Keep the controls while a menu/list is open or the seek bar is dragged."""
        return QApplication.activePopupWidget() is not None or self.slider.isSliderDown()

    def _mouse_tick(self, pos: QPoint | None = None, now: float | None = None):
        if not self._overlay:
            return
        pos = QCursor.pos() if pos is None else pos
        now = time.monotonic() if now is None else now
        local = self.mapFromGlobal(pos)
        if pos != self._last_mouse:
            self._last_mouse = pos
            self._idle_since = now
            self._set_cursor(True)
            near = local.y() >= self.height() - self._reveal_zone()
            if near:
                self._show_controls()
            elif not self._busy():
                self._hide_controls()
        elif now - self._idle_since >= IDLE_HIDE and not self._busy():
            self._hide_controls()
            self._set_cursor(False)

    def _show_controls(self):
        if not self.controls.isVisible():
            self.controls.show()
            self._place_overlays()
            self._layout_sub()

    def _hide_controls(self):
        if self.controls.isVisible():
            self.controls.hide()
            self._place_overlays()
            self._layout_sub()

    def _set_cursor(self, visible: bool):
        if visible == (not self._cursor_hidden):
            return
        self._cursor_hidden = not visible
        for w in (self, self.view, self.view.viewport()):
            if visible:
                w.unsetCursor()
            else:
                w.setCursor(Qt.BlankCursor)

    # ------------------------------------------------------------------ messages / extras
    def show_toast(self, text: str, actions=(), ms: int = 6000):
        if self._pip and not actions:
            return      # the mini window is too small for messages; only offers with buttons (next episode)
        self.toast_label.setText(text)
        for i, (b, act) in enumerate(zip(self.toast_btns, list(actions) + [None, None])):
            self._toast_actions[i] = act[1] if act else None
            b.setText(act[0] if act else "")
            b.setVisible(bool(act))
        self.toast.show()
        self._place_overlays()
        if ms:
            self._toast_timer.start(ms)
        else:
            self._toast_timer.stop()

    def hide_toast(self):
        self.toast.hide()

    def _show_text(self, text: str):
        self.sub.setPlainText(text)
        self._layout_sub()

    def toggle_help(self):
        self.help.setVisible(not self.help.isVisible())
        self._place_overlays()

    def _set_on_top(self, on: bool):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        self.show()
        self._refill_screen()
        self.show_toast("Always on top" if on else "Not on top any more", ms=1500)

    def screenshot(self) -> Path | None:
        img = self.video.videoSink().videoFrame().toImage()
        if img.isNull():
            self.show_toast("No picture to save yet.", ms=2000)
            return None
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.PicturesLocation) or Path.home()) / "Video Capture"
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / f"{self.path.stem} {fmt_time(self.player.position()).replace(':', '-')}.png"
        img.save(str(f))
        self.show_toast(f"Screenshot saved: {f}", [("Open folder", lambda: _open(folder))], ms=5000)
        return f

    def ab_repeat(self):
        p = self.player.position()
        if not self._ab:
            self._ab = [p]
            self.show_toast(f"Repeat from {fmt_time(p)} - press B again at the end point", ms=4000)
        elif len(self._ab) == 1 and p > self._ab[0] + 500:
            self._ab.append(p)
            self.show_toast(f"Repeating {fmt_time(self._ab[0])} – {fmt_time(p)} (B to stop)", ms=4000)
        else:
            self._ab = []
            self.show_toast("Repeat off", ms=1500)

    def next_episode(self):
        self._cd_timer.stop()
        self._countdown = 0
        if not self.reported and self.on_watched:
            self.reported = True
            self.on_watched()
        cb = self.on_next
        if not cb:
            self.close()
            return
        self.player.pause()
        state = self.window_state()
        if state.get("hz_back"):
            self._handing_over, self._hz_back = True, None
        try:
            cb(state)              # the next episode's window takes this one's place (full screen, size, picture)
        except TypeError:
            cb()
        self.close()

    def window_state(self) -> dict:
        """How this window is now, for the next episode's window: same place, full screen / maximized / mini
        player, the Anime4K level that runs well here."""
        st = {"geometry": self._window_geo if self._overlay else self.saveGeometry(), "fullscreen": self.is_full(),
              "maximized": self.isMaximized() or bool(getattr(self, "_was_max", False)), "pip": self._pip,
              "on_top": self.top_action.isChecked()}
        if self._pip and self._pip_saved:      # the big window's place to go back to + the mini window's place
            st["pip_geometry"] = self.saveGeometry()
            st["geometry"], st["maximized"] = self._pip_saved[0], self._pip_saved[2]
        if self.sharp is not None and self.sharp.anime:
            st["a4k_now"] = self.sharp.anime
        if getattr(self, "_hz_back", None) and st["fullscreen"]:
            st["hz_back"] = self._hz_back           # the next episode goes back to it (no flicker in between)
        return st

    def take_state(self, st: dict | None):
        """Show this window the way the previous episode's window was (see window_state)."""
        if not st:
            self.show()
            return
        self.setProperty("vc_no_fit", True)
        if st.get("hz_back"):
            self._hz_back = tuple(st["hz_back"])
        if st.get("a4k_now"):
            self._a4k_now = st["a4k_now"]
        if st.get("on_top"):
            self.top_action.setChecked(True)
        if st.get("pip"):
            if st.get("geometry"):
                self.restoreGeometry(st["geometry"])
            self.showMaximized() if st.get("maximized") else self.show()
            self.enter_pip()
            if st.get("pip_geometry"):
                self.restoreGeometry(st["pip_geometry"])
            return
        if st.get("geometry"):
            self.restoreGeometry(st["geometry"])
        if st.get("fullscreen"):
            self._was_max = bool(st.get("maximized"))
            self._was_max_given = True
            self.show()
            self.enter_fullscreen()
        elif st.get("maximized"):
            self.showMaximized()
        else:
            self.show()

    # ------------------------------------------------------------------ mini player (picture-in-picture)
    def toggle_pip(self):
        self.exit_pip() if self._pip else self.enter_pip()

    def enter_pip(self):
        if self._pip:
            return
        geo = self._window_geo if self.is_full() else None
        if self.is_full():
            self.exit_fullscreen()
        self._pip_saved = (geo or self.saveGeometry(), self.windowFlags(), self.isMaximized())
        self._pip = True
        self.controls.hide()
        self.help.hide()
        self.preview.hide()
        if not self._countdown:
            self.hide_toast()
        scr = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        vs = self.video.nativeSize()
        ratio = vs.width() / vs.height() if vs.height() > 0 else 16 / 9
        w = max(320, min(560, scr.width() // 4))
        h = int(w / ratio)
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setMinimumSize(200, 112)
        self.showNormal()
        self.setGeometry(scr.right() - w - 24, scr.bottom() - h - 24, w, h)
        self.show()
        self._pip_timer.start()
        QTimer.singleShot(0, self._layout)

    def exit_pip(self):
        if not self._pip:
            return
        self._pip = False
        self._pip_timer.stop()
        for w in (self.pip_bar, self.pip_grip, self.pip_line):
            w.hide()
        geo, flags, was_max = self._pip_saved or (None, Qt.Window, False)
        on_top = self.top_action.isChecked()
        self.setWindowFlags((flags & ~Qt.WindowStaysOnTopHint) | (Qt.WindowStaysOnTopHint if on_top else Qt.Widget))
        self.setMinimumSize(0, 0)
        self.controls.show()
        if geo is not None:
            self.restoreGeometry(geo)
        self.showMaximized() if was_max else self.showNormal()
        self.raise_()
        self.activateWindow()
        QTimer.singleShot(0, self._layout)

    def _pip_progress(self):
        d = self.player.duration()
        frac = self.player.position() / d if d > 0 else 0
        self.pip_line.setGeometry(0, self.height() - 3, int(self.width() * frac), 3)

    def _pip_tick(self):
        """Mini player: buttons and the progress line only while the mouse is over the window."""
        if not self._pip:
            return
        inside = self.frameGeometry().contains(QCursor.pos())
        for w in (self.pip_bar, self.pip_grip, self.pip_line):
            if w.isVisible() != inside:
                w.setVisible(inside)
        if inside:
            self._place_overlays()

    # ------------------------------------------------------------------ picture: sharpen / Anime4K (GPU)
    @staticmethod
    def _limit(mode: str) -> int:
        import sharpen
        return sharpen.ANIME4K_MAX_HEIGHT if mode == "anime4k" else sharpen.MAX_SOURCE_HEIGHT

    def _native_size(self, size):
        """The video's own size is known: switch the chosen picture mode on by itself if it suits the video."""
        if self._picture != "normal" and self.sharp is None and 0 < size.height() <= self._limit(self._picture):
            self._sharpen_on(quiet=True)

    def picture_name(self) -> str:
        import anime4k
        if self.sharp is None:
            return "Normal"
        return f"Anime4K {anime4k.MODE_NAMES[self.sharp.anime]}" if self.sharp.anime else "Sharpen"

    def set_picture(self, mode: str, quiet: bool = False):
        self._picture = mode
        self.settings["player_picture"] = mode
        self.settings["player_sharpen"] = mode == "sharpen"
        if mode != "normal":
            self.settings["player_picture_last"] = mode
        self.save_settings()
        if not self.pic_actions[mode].isChecked():
            self.pic_actions[mode].setChecked(True)
        was = self.sharp is not None
        self._sharpen_off(quiet=True)
        if mode == "normal":
            if was and not quiet:
                self.show_toast("Picture: normal", ms=1500)
            return
        h = self.video.nativeSize().height()
        if h > self._limit(mode):
            what = "Sharpen is for 720p and lower" if mode == "sharpen" else "Anime4K is for 1080p and lower"
            self.show_toast(f"{what} - this video is {int(h)}p already. It will be used for smaller videos.", ms=4000)
            return
        if h > 0:
            self._sharpen_on(quiet=quiet)

    def set_anime4k_level(self, level: str):
        self._a4k_level = level
        self._a4k_now = ""
        self.settings["player_anime4k"] = level
        self.save_settings()
        self.set_picture("anime4k")

    def toggle_picture(self):
        """E: the last used mode (Sharpen or Anime4K) on / off."""
        if self._picture != "normal":
            self.set_picture("normal")
        else:
            self.set_picture(self.settings.get("player_picture_last") or "anime4k")

    # ------------------------------------------------------------------ upscaling stats (I)
    def toggle_stats(self):
        on = not self.stats.isVisible()
        self.settings["player_stats"] = on
        self.save_settings()
        if on:
            self._stats_samples = []
            self._stats_timer.start()
            self._stats_tick()
            self.stats.show()
        else:
            self._stats_timer.stop()
            self.stats.hide()
        self._place_overlays()

    def stats_numbers(self) -> dict:
        """What the live picture does now: {mode, src (w, h), out (w, h), scale, recent: (shown, received),
        total: (shown, received), gpu_ms, upload_ms, budget_ms, renderer}."""
        import sharpen
        s = self.sharp
        ns = self.video.nativeSize()
        src = (int(ns.width()), int(ns.height()))
        d = {"mode": self.picture_name(), "src": src, "out": None, "scale": 0.0, "recent": (0, 0), "total": (0, 0),
             "gpu_ms": 0.0, "upload_ms": 0.0, "budget_ms": 0.0, "renderer": sharpen.RENDERER, "chosen": ""}
        if self._picture == "anime4k" and s is not None and s.anime and s.anime != self._a4k_level:
            import anime4k
            d["chosen"] = anime4k.MODE_NAMES.get(self._a4k_level, self._a4k_level)
        if s is None:
            return d
        dpr = self.view.viewport().devicePixelRatioF() if self.view.viewport() else 1.0
        w, h = s.size[0] * dpr, s.size[1] * dpr
        fw, fh = s.fw or src[0], s.fh or src[1]
        if fw and fh and w and h:
            k = sharpen.fit_scale(w, h, fw, fh)
            d["out"], d["scale"] = (int(fw * k), int(fh * k)), k
        d["total"] = (s.shown, s.received)
        if self._stats_samples:
            t0, r0, s0 = self._stats_samples[0]
            d["recent"] = (s.shown - s0, s.received - r0)
        d["gpu_ms"], d["upload_ms"] = s.gpu_ms(), s.average_ms()
        try:
            fps = float(self.player.metaData().value(QMediaMetaData.VideoFrameRate) or 0)
        except (TypeError, ValueError):
            fps = 0.0
        d["budget_ms"] = 1000 / fps if fps > 1 else 1000 / 23.976
        return d

    def _stats_tick(self):
        s = self.sharp
        now = time.monotonic()
        if s is not None:
            if self._stats_samples and s.received < self._stats_samples[-1][1]:
                self._stats_samples = []          # the picture was switched (new counters)
            self._stats_samples.append((now, s.received, s.shown))
            self._stats_samples = [x for x in self._stats_samples if now - x[0] <= 10.5]
        else:
            self._stats_samples = []
        d = self.stats_numbers()

        def pct(a, b):
            return f"{a:,} of {b:,} ({100 * a / b:.1f}%)" if b else "-"
        rows = [("Picture", d["mode"] + (f" (you chose {d['chosen']}; this GPU is too slow for it here)"
                                        if d["chosen"] else ""))]
        sw, sh = d["src"]
        if s is None:
            rows.append(("Frames upscaled", "none - normal picture (press E to switch Anime4K on)"))
            rows.append(("Video", f"{sw}×{sh}" if sw else "-"))
        else:
            out = d["out"]
            rows.append(("Video → screen", f"{sw}×{sh} → {out[0]}×{out[1]} (×{d['scale']:.2f})" if out else
                         f"{sw}×{sh}"))
            rows.append(("Upscaled, last 10 s", pct(*d["recent"])))
            rows.append(("Upscaled since on", pct(*d["total"])))
            if s.anime:
                busy = d["gpu_ms"] / d["budget_ms"] * 100 if d["budget_ms"] else 0
                rows.append(("GPU per frame", f"{d['gpu_ms']:.1f} ms of {d['budget_ms']:.1f} ms ({busy:.0f}% busy)"
                             f" · upload {d['upload_ms']:.1f} ms"))
            else:
                rows.append(("Per frame", f"upload + sharpen {d['upload_ms']:.1f} ms of {d['budget_ms']:.1f} ms"))
            if not self.player.playbackState() == QMediaPlayer.PlayingState:
                rows.append(("", "(paused - counting while playing)"))
        rows.append(("Drawn by", d["renderer"] or "(not known yet)"))
        hz = self.hz_info()
        fps = self.video_fps()
        rows.append(("Screen", hz["text"] + (f" · video {fps:.3f} fps" if fps else "")))
        if hz["best"] > hz["hz"]:
            rows.append(("", f"⚠ below its best: More → Picture → Switch this screen to {hz['best']} Hz"))
        self.stats.setText("<table cellspacing=0 cellpadding=1>" + "".join(
            f"<tr><td style='color:#9aa3b5;padding-right:12px'>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>"
            for k, v in rows) + "</table><div style='color:#777'>I to close</div>")
        self.stats.adjustSize()
        self._place_overlays()

    # ------------------------------------------------------------------ the screen's refresh rate (Hz)
    def _screen_dev(self) -> str | None:
        import display_hz
        try:
            return display_hz.device_of_window(int(self.winId()))   # None = the main screen
        except (TypeError, ValueError, RuntimeError):
            return None

    def video_fps(self) -> float:
        try:
            fps = float(self.player.metaData().value(QMediaMetaData.VideoFrameRate) or 0)
        except (TypeError, ValueError):
            fps = 0.0
        if fps <= 1 and getattr(self, "_probe_fps", None) is None:
            try:
                import upscale
                self._probe_fps = float(upscale.probe(str(self.path))["fps"])
            except Exception:  # noqa: BLE001
                self._probe_fps = 0.0
        return fps if fps > 1 else (getattr(self, "_probe_fps", 0.0) or 0.0)

    def hz_info(self) -> dict:
        import display_hz
        try:
            return display_hz.describe(self._screen_dev(), self.video_fps())
        except Exception:  # noqa: BLE001 - only shows
            return {"hz": 0, "best": 0, "rates": [], "even": False, "pick": None, "text": "unknown"}

    def _hz_lines(self):
        d = self.hz_info()
        self.hz_action.setText(f"Screen: {d['text']}")
        if d["best"] > d["hz"]:
            self.hz_best_action.setText(f"Switch this screen to {d['best']} Hz (its best - kept in Windows)")
            self.hz_best_action.setEnabled(True)
        else:
            self.hz_best_action.setText(f"This screen runs at its best rate ({d['hz']} Hz)" if d["hz"] else
                                        "Screen refresh rate: unknown")
            self.hz_best_action.setEnabled(False)

    def screen_best_hz(self):
        """The button: the highest rate Windows offers here (= what the screen and the cable can do), kept."""
        import display_hz
        d = self.hz_info()
        if not d["best"] or d["best"] <= d["hz"]:
            return
        ok, why = display_hz.set_hz(self._screen_dev(), d["best"], keep=True)
        self.show_toast(f"Screen switched to {d['best']} Hz." if ok else f"Couldn't switch to {d['best']} Hz: {why}",
                        ms=4000)

    def _play4k_toggled(self, on: bool):
        self.settings["play_4k"] = bool(on)
        self.save_settings()
        self.show_toast("4K copies play first from now on." if on else
                        "The original files play from now on (4K copies only from their menu).", ms=3000)

    def _auto_hz_toggled(self, on: bool):
        self.settings["player_auto_hz"] = bool(on)
        self.save_settings()
        if on and (self.isFullScreen() or self._overlay):
            self._match_hz()
        elif not on:
            self._hz_restore()

    def _match_hz(self):
        """Full screen + "switch the Hz" on: the rate that shows the video evenly (24 fps -> 144 / 120 Hz),
        until full screen ends (not saved in Windows)."""
        if not self.settings.get("player_auto_hz"):
            return
        import display_hz
        d = self.hz_info()
        if not d["pick"] or d["pick"] == d["hz"] or d["even"] and d["hz"] >= 100:
            return      # (a 120 Hz screen already shows 24 fps evenly: it stays at the rate the user chose)
        dev = self._screen_dev()
        ok, why = display_hz.set_hz(dev, d["pick"], keep=False)
        if ok:
            if not getattr(self, "_hz_back", None):
                self._hz_back = (dev, d["hz"])
                self.settings["hz_restore"] = [dev, d["hz"]]     # if the app is closed before going back
                self.save_settings()
            self.show_toast(f"Screen at {d['pick']} Hz for this video (back to {self._hz_back[1]} Hz after).",
                            ms=3000)
        else:
            self.show_toast(f"Couldn't switch the screen to {d['pick']} Hz: {why}", ms=4000)

    def _hz_restore(self):
        back = getattr(self, "_hz_back", None)
        self._hz_back = None
        if back:
            import display_hz
            display_hz.set_hz(back[0], int(back[1]), keep=False)
            self.settings.pop("hz_restore", None)
            self.save_settings()

    def _gpu_line(self):
        self._hz_lines()
        import sharpen
        r = sharpen.RENDERER
        if not r:
            self.gpu_action.setText("Live picture drawn by: (switch Anime4K on to see)")
        else:
            cpu = any(x in r.lower() for x in ("llvmpipe", "software", "gdi generic", "warp"))
            self.gpu_action.setText(f"Live picture drawn by: {r}" + ("  - the CPU (no GPU driver!)" if cpu else ""))

    def _fill_make4k(self):
        """The kinds of 4K copy this episode doesn't have yet."""
        import upscale
        m, have = self.make4k_menu, upscale.copies(str(self.src))
        m.clear()
        for e in upscale.ENGINES:
            if e not in have:
                m.addAction(upscale.full_name(e, self.settings), lambda k=e: self.make_4k(k))
        if m.isEmpty():
            m.addAction("It has them all").setEnabled(False)

    def make_4k(self, engine: str):
        import upscale
        why = upscale.missing(engine)
        if why:
            self.show_toast(why, ms=5000)
            return
        if self.src.parent.name == "4K":
            self.show_toast("This is a 4K copy already.", ms=2500)
            return
        if engine in upscale.copies(str(self.src)):
            self.show_toast("That 4K copy is made already.", ms=2500)
            return
        upscale.jobs(self.settings, self.save_settings).add(str(self.src), engine,
                                                             self.settings.get("player_anime4k") or "balanced",
                                                             mult=upscale.smooth_mult(self.settings))
        self.show_toast(f"{upscale.full_name(engine, self.settings)} is in the list - progress at the bottom of "
                        "the main window. It goes on in the background while you watch.", ms=5000)

    def open_upscale_info(self):
        import upscale_dialog
        was_playing = self.player.playbackState() == QMediaPlayer.PlayingState
        if was_playing:
            self.player.pause()

        def use_live(level: str):
            self._a4k_level = level
            self.level_actions[level].setChecked(True)
            self.set_picture("anime4k")

        upscale_dialog.UpscaleDialog(self, source=str(self.src), settings=self.settings, save_settings=self.save_settings,
                                     colors=self.colors, at=self.player.position() / 1000,
                                     on_use_live=use_live).exec()
        if was_playing:
            self.player.play()

    def _set_viewport(self, vp: QWidget):
        self.view.setViewport(vp)
        self._refill_screen()     # the first OpenGL picture makes Qt build the window anew, as a normal one
        vp.installEventFilter(self)
        vp.setMouseTracking(True)
        if self._cursor_hidden:
            vp.setCursor(Qt.BlankCursor)

    def _sharpen_on(self, quiet: bool = False, level: str | None = None):
        if self.sharp is not None:
            return
        try:
            import sharpen
            from PySide6.QtOpenGLWidgets import QOpenGLWidget
        except ImportError as e:
            self.show_toast(f"Sharpen picture is not available: {e}", ms=4000)
            return
        anime = (level or self._a4k_now or self._a4k_level) if self._picture == "anime4k" else ""
        self.sharp = sharpen.SharpenItem(anime=anime)
        self.sharp.setZValue(1)
        self.scene.addItem(self.sharp)
        self._set_viewport(QOpenGLWidget())
        self.view.setBackgroundBrush(Qt.black)
        self.video.videoSink().videoFrameChanged.connect(self.sharp.frame)
        frame = self.video.videoSink().videoFrame()
        if frame.isValid():
            self.sharp.frame(frame)
        self.video.hide()
        self._layout()
        self._sharp_note = not quiet
        QTimer.singleShot(3000, self._sharpen_check)
        if not quiet:
            self.show_toast(f"Picture: {self.picture_name()} (E to switch off)", ms=2000)

    def _sharpen_off(self, reason: str = "", quiet: bool = False):
        if self.sharp is None:
            return
        try:
            self.video.videoSink().videoFrameChanged.disconnect(self.sharp.frame)
        except (RuntimeError, TypeError):
            pass
        self.scene.removeItem(self.sharp)
        self._free_gl()
        self.sharp = None
        self.video.show()
        self._set_viewport(QWidget())
        self._layout()
        if reason:
            self.show_toast(reason, ms=6000)
        elif self._sharp_note and not quiet:
            self.show_toast("Picture: normal", ms=1500)

    def _sharpen_check(self):
        """Every 3 s while on: switch off if OpenGL failed; if decoded frames don't all reach the screen (the GPU
        is too slow for this video at this size), use a lighter Anime4K level (High -> Balanced -> Fast ->
        Sharpen) or switch the sharpening off."""
        import anime4k
        import sharpen
        s = self.sharp
        if s is None:
            return
        if s.failed:
            self._sharpen_off(f"{self.picture_name()} doesn't work on this PC ({s.failed[:80]}) - normal picture.")
            self._picture = "normal"
            self.pic_actions["normal"].setChecked(True)
            return
        playing = self.player.playbackState() == QMediaPlayer.PlayingState
        last = getattr(s, "_seen", None)
        now = time.monotonic()
        pos = self.player.position()
        s._seen = (s.received, s.shown, playing, now, pos)
        if last is None or not playing or not last[2]:
            QTimer.singleShot(3000, self._sharpen_check)   # judge it over 3 s of playing
            return
        # Not a fair test (the picture isn't drawn / a burst of frames): minimized, a seek or jump, a resize or
        # full-screen switch just now. These used to look "too slow" and stepped the picture down to normal.
        el = (now - last[3]) * 1000
        unfair = (self.isMinimized() or not self.isVisible() or abs((pos - last[4]) - el) > 1200
                  or now - getattr(self, "_resized_at", 0.0) < 4)
        got, shown = s.received - last[0], s.shown - last[1]
        slow_now = not unfair and got >= 24 and shown < got * sharpen.MIN_SHOWN
        s._slow = (getattr(s, "_slow", 0) + 1) if slow_now else 0
        if s._slow >= 3:     # slow for ~9 s in a row: really too heavy for this GPU at this size
            slow = f"{self.picture_name()} is too slow for this video here ({shown} of {got} frames shown)"
            levels = list(anime4k.MODES)
            if s.anime and levels.index(s.anime) > 0:
                lower = levels[levels.index(s.anime) - 1]
                self._sharpen_off(quiet=True)
                self._sharpen_on(quiet=True, level=lower)
                self._a4k_now = lower       # the next episode (same window state) starts at this level
                self.show_toast(f"{slow} - using {anime4k.MODE_NAMES[lower]}.", ms=5000)
                return
            if s.anime and self.video.nativeSize().height() <= self._limit("sharpen"):
                self._sharpen_off(quiet=True)          # small video: the light Sharpen shader still helps
                self._picture = "sharpen"
                self._sharpen_on(quiet=True)
                self._picture = "anime4k"
                self.show_toast(f"{slow} - using Sharpen instead.", ms=5000)
                return
            s._slow = 0      # already the lightest level: keep it on (some dropped frames beat no upscaling)
        QTimer.singleShot(3000, self._sharpen_check)

    def _free_gl(self):
        """Free the picture's GPU objects while their GL context still exists, and collect garbage right here:
        GL objects freed later by the garbage collector (no context current) crashed Qt (2026-12-02)."""
        vp = self.view.viewport()
        if self.sharp is None or not hasattr(vp, "makeCurrent"):
            return
        try:
            vp.makeCurrent()
            self.sharp.release_gl()
            import gc
            gc.collect()
            vp.doneCurrent()
        except RuntimeError:
            pass

    def closeEvent(self, ev):
        self._awake.close()
        self._pip_timer.stop()
        self._cd_timer.stop()
        self._stats_timer.stop()
        self.thumbs.close()
        if self.booster is not None and self.booster.active:
            self.booster.off()
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._remember_delay()
        if self._sync_stop is not None:
            self._sync_stop.set()
        if getattr(self, "_extract_stop", None) is not None:
            self._extract_stop.set()       # (reading a subtitle track of a big file goes on for a minute otherwise)
        if self.on_position and not self._closing:
            self.on_position(self.player.position() / 1000, self.player.duration() / 1000)
        if not getattr(self, "_handing_over", False):
            self._hz_restore()
        self._closing = True   # stop() jumps to 0:00 - that must not overwrite where you stopped
        if self.sharp is not None:   # no more frames into the GL picture while the window goes away
            try:
                self.video.videoSink().videoFrameChanged.disconnect(self.sharp.frame)
            except (RuntimeError, TypeError):
                pass
            self._free_gl()
        # not self.player.stop(): PySide keeps Python locked during it, while stop() waits for Qt's sound thread -
        # which may be waiting for Python: the whole app froze (2026-12-24). invokeMethod lets Python go first.
        QMetaObject.invokeMethod(self.player, "stop", Qt.DirectConnection)
        super().closeEvent(ev)


def _open(folder: Path):
    import os
    try:
        os.startfile(str(folder))
    except OSError:
        pass


def _lang(md) -> str:
    lang = md.value(QMediaMetaData.Language)
    try:
        from PySide6.QtCore import QLocale
        if lang and int(lang.value if hasattr(lang, "value") else lang):
            return QLocale.languageToCode(lang)
    except Exception:
        pass
    return ""


def _track_name(md, fallback: str) -> str:
    lang = md.value(QMediaMetaData.Language)
    title = md.value(QMediaMetaData.Title)
    try:
        from PySide6.QtCore import QLocale
        lang_name = QLocale.languageToString(lang) if lang and int(lang.value if hasattr(lang, "value") else lang) \
            else ""
    except Exception:
        lang_name = ""
    parts = [p for p in (title, lang_name) if p and str(p) not in ("AnyLanguage", "C")]
    return " · ".join(str(p) for p in parts) or fallback
