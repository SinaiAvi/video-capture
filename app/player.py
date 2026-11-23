"""Built-in video player (Qt Multimedia, FFmpeg inside: MKV/MP4/WebM/AVI, H.264/HEVC/AV1, ...).

- Embedded subtitle and audio tracks can be switched; subtitle files (.srt / .vtt / .ass / .ssa) can be
  added from disk and shifted in time (subtitle delay).
- Remembers where you stopped (resume), speed 0.5x-2x, skip intro (+85 s), +/-10 s, fullscreen,
  next episode, volume. Keyboard: Space, Left/Right, Up/Down, F, Esc, N, S, [ ].
- At 85% of an episode it reports "watched" once (on_watched callback).
"""

import html
import re
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGraphicsScene, QGraphicsTextItem, QGraphicsView, QHBoxLayout,
                               QLabel, QPushButton, QSlider, QToolButton, QVBoxLayout, QWidget, QDoubleSpinBox)
from PySide6.QtCore import QSizeF

import theme

WATCHED_FRACTION = 0.85
SUB_EXT = (".srt", ".vtt", ".ass", ".ssa")


# ----------------------------------------------------------------------------- subtitle files
def _ts(s: str) -> float:
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    sec = float(parts[-1])
    if len(parts) >= 2:
        sec += int(parts[-2]) * 60
    if len(parts) >= 3:
        sec += int(parts[-3]) * 3600
    return sec


def parse_subtitles(path: Path) -> list[tuple[float, float, str]]:
    """[(start, end, text)] from an .srt/.vtt/.ass/.ssa file (styling dropped)."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1255", "latin-1"):  # cp1255 = old Hebrew subtitle files
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    cues = []
    if path.suffix.lower() in (".ass", ".ssa"):
        fmt = None
        for line in text.splitlines():
            if line.startswith("Format:") and fmt is None and "Start" in line:
                fmt = [x.strip().lower() for x in line[7:].split(",")]
            elif line.startswith("Dialogue:") and fmt:
                vals = line[9:].split(",", len(fmt) - 1)
                d = dict(zip(fmt, vals))
                t = re.sub(r"\{[^}]*\}", "", d.get("text", "")).replace("\\N", "\n").replace("\\n", "\n")
                cues.append((_ts(d["start"]), _ts(d["end"]), t.strip()))
    else:
        for block in re.split(r"\n\s*\n", text.replace("\r", "")):
            m = re.search(r"([\d:.,]+)\s*-->\s*([\d:.,]+)", block)
            if not m:
                continue
            body = block[m.end():].split("\n", 1)
            t = body[1] if len(body) > 1 else ""
            t = re.sub(r"<[^>]+>", "", t).strip()
            if t:
                cues.append((_ts(m.group(1)), _ts(m.group(2)), t))
    cues.sort()
    return cues


def find_subtitle_files(video: Path) -> list[Path]:
    """Subtitle files next to the video with the same name (e.g. 'Show S01E02.he.srt')."""
    stem = video.stem.lower()
    try:
        return sorted(p for p in video.parent.iterdir()
                      if p.suffix.lower() in SUB_EXT and p.name.lower().startswith(stem))
    except OSError:
        return []


def fmt_time(ms: int) -> str:
    s = max(0, ms // 1000)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


# ----------------------------------------------------------------------------- player window
class PlayerWindow(QWidget):
    def __init__(self, path: str, title: str = "", colors: dict | None = None, resume: float = 0.0,
                 on_watched=None, on_position=None, on_next=None, settings: dict | None = None,
                 save_settings=None, segments_loader=None):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.path = Path(path)
        self.colors = colors or theme.DARK
        self.on_watched, self.on_position, self.on_next = on_watched, on_position, on_next
        self.settings = settings if settings is not None else {}
        self.save_settings = save_settings or (lambda: None)
        # intro / recap / credits times from AniSkip / IntroDB: segments_loader(duration_sec) -> [segments]
        self.segments_loader = segments_loader
        self.segments: list = []
        self._seg_result = None
        self._skipped: set = set()
        self.reported = False
        self.ext_cues: list[tuple[float, float, str]] = []
        self.sub_delay = 0.0
        self.setWindowTitle(title or self.path.stem)
        self.resize(1100, 680)
        self.setStyleSheet(f"background: #000; color: {self.colors['text']};")

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(0.9)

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
        self.sub = QGraphicsTextItem()
        self.sub.setZValue(2)
        self.scene.addItem(self.sub)
        self.view.installEventFilter(self)
        self.view.viewport().installEventFilter(self)

        # controls
        self.controls = QWidget()
        self.controls.setStyleSheet(f"background: {self.colors['side']};")
        cv = QVBoxLayout(self.controls)
        cv.setContentsMargins(12, 6, 12, 8)
        row1 = QHBoxLayout()
        self.pos_label = QLabel("0:00")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.dur_label = QLabel("0:00")
        row1.addWidget(self.pos_label)
        row1.addWidget(self.slider, 1)
        row1.addWidget(self.dur_label)
        cv.addLayout(row1)
        row2 = QHBoxLayout()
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
        self.delay = QDoubleSpinBox()
        self.delay.setRange(-60, 60)
        self.delay.setSingleStep(0.25)
        self.delay.setSuffix(" s")
        self.delay.setToolTip("Subtitle delay: positive = later ( [ / ] keys )")
        self.delay.valueChanged.connect(self._set_delay)
        row2.addWidget(self.delay)
        row2.addWidget(QLabel("Audio"))
        self.audio_combo = QComboBox()
        self.audio_combo.setMinimumWidth(120)
        self.audio_combo.activated.connect(lambda i: self.player.setActiveAudioTrack(i))
        row2.addWidget(self.audio_combo)
        self.speed = QComboBox()
        for s in ("0.5x", "0.75x", "1x", "1.25x", "1.5x", "1.75x", "2x"):
            self.speed.addItem(s)
        self.speed.setCurrentText("1x")
        self.speed.currentTextChanged.connect(lambda t: self.player.setPlaybackRate(float(t[:-1])))
        row2.addWidget(self.speed)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(90)
        self.vol.setFixedWidth(90)
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        row2.addWidget(self._btn("volume", "Mute (M)", lambda: self.audio.setMuted(not self.audio.isMuted())))
        row2.addWidget(self.vol)
        row2.addWidget(self._btn("fullscreen", "Fullscreen (F / double-click)", self.toggle_fullscreen))
        cv.addLayout(row2)

        self.skip_btn = QPushButton("Skip intro", self)
        self.skip_btn.setCursor(Qt.PointingHandCursor)
        self.skip_btn.setStyleSheet("QPushButton { background: rgba(20,20,20,0.85); color: white; border: 1px solid "
                                    "rgba(255,255,255,0.6); border-radius: 6px; padding: 10px 22px; font-size: 13pt; "
                                    "font-weight: 600; } QPushButton:hover { background: white; color: black; }")
        self.skip_btn.clicked.connect(self.skip_segment)
        self.skip_btn.hide()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.controls)

        for key, fn in [("Space", self.toggle), ("Left", lambda: self.seek(-10)), ("Right", lambda: self.seek(10)),
                        ("Up", lambda: self.vol.setValue(self.vol.value() + 5)),
                        ("Down", lambda: self.vol.setValue(self.vol.value() - 5)), ("F", self.toggle_fullscreen),
                        ("Escape", self.exit_fullscreen), ("S", self.skip_segment), ("M",
                        lambda: self.audio.setMuted(not self.audio.isMuted())),
                        ("[", lambda: self.delay.setValue(self.delay.value() - 0.25)),
                        ("]", lambda: self.delay.setValue(self.delay.value() + 0.25))]:
            QShortcut(QKeySequence(key), self, activated=fn)
        if on_next:
            QShortcut(QKeySequence("N"), self, activated=self.next_episode)

        self.player.durationChanged.connect(self._duration)
        self.player.positionChanged.connect(self._position)
        self.player.tracksChanged.connect(self._tracks)
        self.player.playbackStateChanged.connect(self._state)
        self.player.errorOccurred.connect(lambda e, s: self.sub.setPlainText(f"Cannot play this file: {s}"))
        self._resume = resume
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(lambda: self.isFullScreen() and self.controls.hide())
        self.setMouseTracking(True)
        self.view.setMouseTracking(True)
        self.view.viewport().setMouseTracking(True)

        self.player.setSource(QUrl.fromLocalFile(str(self.path)))
        self.player.play()
        self._fill_subs()
        for i, f in enumerate(find_subtitle_files(self.path)):  # same-name files next to the video: use the first
            self.load_subtitle_file(f, select=i == 0)

    def _btn(self, ic, tip, fn):
        b = QToolButton()
        b.setIcon(theme.icon(ic, self.colors["text"], 18))
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.clicked.connect(fn)
        return b

    # ------------------------------------------------------------------ playback
    def toggle(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def seek(self, sec: float):
        self.player.setPosition(max(0, min(self.player.duration(), self.player.position() + int(sec * 1000))))

    def _state(self, st):
        self.play_btn.setIcon(theme.icon("pause" if st == QMediaPlayer.PlayingState else "play",
                                         self.colors["text"], 18))

    # ------------------------------------------------------------------ intro / recap / credits
    def _load_segments(self, duration: float):
        if not self.segments_loader or self._seg_result is not None:
            return
        self._seg_result = []
        import threading

        def work():
            try:
                self._seg_result = self.segments_loader(duration) or []
            except Exception:
                self._seg_result = []
        threading.Thread(target=work, daemon=True).start()

    def _auto_skip_changed(self, on: bool):
        self.settings["auto_skip_intro"] = on
        self.save_settings()

    def _segment_now(self, t: float):
        import intros
        if not self.segments and self._seg_result:
            self.segments = self._seg_result
            self.jump.setVisible(False)
        seg = intros.at(self.segments, t)
        if seg is None:
            self.skip_btn.hide()
            return
        if seg["type"] == "credits":
            label = "Next episode ▶" if self.on_next else "Skip credits"
        else:
            label = {"intro": "Skip intro", "recap": "Skip recap"}[seg["type"]]
            key = (seg["type"], seg["start"])
            if self.auto_skip.isChecked() and key not in self._skipped:
                self._skipped.add(key)
                self.player.setPosition(int(seg["end"] * 1000))
                return
        self.skip_btn.setText(label)
        self._place_skip_btn()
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

    def _place_skip_btn(self):
        r = self.view.geometry()
        self.skip_btn.adjustSize()
        self.skip_btn.move(r.right() - self.skip_btn.width() - 28, r.bottom() - self.skip_btn.height() - 70)

    def _duration(self, d: int):
        self.slider.setRange(0, d)
        self.dur_label.setText(fmt_time(d))
        if self._resume and d and self._resume * 1000 < d * 0.95:
            self.player.setPosition(int(self._resume * 1000))
            self._resume = 0

    def _position(self, p: int):
        if not self.slider.isSliderDown():
            self.slider.setValue(p)
        self.pos_label.setText(fmt_time(p))
        d = self.player.duration()
        if d > 60_000 and not self.reported and p >= d * WATCHED_FRACTION:
            self.reported = True
            if self.on_watched:
                self.on_watched()
        if self.on_position and p % 5000 < 300:  # about every 5 s
            self.on_position(p / 1000, d / 1000)
        self._update_sub(p / 1000)
        if d > 0:
            self._load_segments(d / 1000)
            self._segment_now(p / 1000)

    # ------------------------------------------------------------------ tracks & subtitles
    def _tracks(self):
        self.audio_combo.clear()
        for i, md in enumerate(self.player.audioTracks()):
            self.audio_combo.addItem(_track_name(md, f"Audio {i + 1}"))
        self.audio_combo.setCurrentIndex(max(0, self.player.activeAudioTrack()))
        self._fill_subs()

    def _fill_subs(self):
        """Rebuild the subtitle menu, keeping the current choice. Item data: "off", "emb:N", "file:NAME", "add"."""
        choice = getattr(self, "_sub_choice", None)
        self.sub_combo.blockSignals(True)
        self.sub_combo.clear()
        self.sub_combo.addItem("Off", "off")
        for i, md in enumerate(self.player.subtitleTracks()):
            self.sub_combo.addItem(_track_name(md, f"Track {i + 1}"), f"emb:{i}")
        for name, cues in getattr(self, "_ext_files", []):
            self.sub_combo.addItem(f"File: {name}", f"file:{name}")
        self.sub_combo.addItem("Add subtitle file…", "add")
        self.sub_combo.addItem("Search online (Wizdom / OpenSubtitles)…", "online")
        self.sub_combo.blockSignals(False)
        if choice is None and self.player.subtitleTracks():
            choice = "emb:0"  # default: first embedded track, like most players
        idx = self.sub_combo.findData(choice) if choice else 0
        if idx >= 0 and choice != getattr(self, "_applied", None):
            self.sub_combo.setCurrentIndex(idx)
            self._sub_chosen(idx)
        elif idx >= 0:
            self.sub_combo.setCurrentIndex(idx)

    def _sub_chosen(self, idx: int):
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
        self._sub_choice = self._applied = data
        self.ext_cues = []
        if kind == "emb":
            self.player.setActiveSubtitleTrack(int(val))
        else:
            self.player.setActiveSubtitleTrack(-1)
            if kind == "file":
                self.ext_cues = dict(self._ext_files).get(val, [])
        self.sub.setPlainText("")

    def load_subtitle_file(self, path: Path, select: bool = True):
        try:
            cues = parse_subtitles(path)
        except OSError as e:
            self.sub.setPlainText(f"Could not read {path.name}: {e}")
            return
        self._ext_files = [x for x in getattr(self, "_ext_files", []) if x[0] != path.name] + [(path.name, cues)]
        self._fill_subs()
        if select:
            self._sub_choice = f"file:{path.name}"
            idx = self.sub_combo.findData(self._sub_choice)
            self.sub_combo.setCurrentIndex(idx)
            self._sub_chosen(idx)

    def _embedded_sub(self, text: str):
        self._embedded_text = text or ""
        self._update_sub(self.player.position() / 1000)

    def _set_delay(self, v: float):
        self.sub_delay = v

    def _update_sub(self, t: float):
        if self.ext_cues:
            t -= self.sub_delay
            text = "\n".join(c[2] for c in self.ext_cues if c[0] <= t <= c[1])
        else:
            text = self._embedded_text
        if text != getattr(self, "_shown", None):
            self._shown = text
            rtl = any("֐" <= ch <= "ۿ" for ch in text)
            body = html.escape(text).replace("\n", "<br>")
            self.sub.setHtml(f"<div dir='{'rtl' if rtl else 'ltr'}' align='center' style='color:white; "
                             f"font-size:26px; font-weight:600;'>{body}</div>" if text else "")
            self._layout_sub()

    # ------------------------------------------------------------------ layout / window
    def _layout(self):
        r = self.view.viewport().rect()
        self.scene.setSceneRect(0, 0, r.width(), r.height())
        self.video.setSize(QSizeF(r.width(), r.height()))
        self._layout_sub()

    def _layout_sub(self):
        r = self.view.viewport().rect()
        self.sub.setTextWidth(r.width() * 0.9)
        h = self.sub.boundingRect().height()
        self.sub.setPos(r.width() * 0.05, r.height() - h - max(30, r.height() * 0.06))
        # dark outline effect via shadow
        from PySide6.QtWidgets import QGraphicsDropShadowEffect
        if not self.sub.graphicsEffect():
            eff = QGraphicsDropShadowEffect()
            eff.setBlurRadius(8)
            eff.setOffset(0, 0)
            eff.setColor(Qt.black)
            self.sub.setGraphicsEffect(eff)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Resize:
            QTimer.singleShot(0, self._layout)
        elif ev.type() == QEvent.MouseButtonDblClick:
            self.toggle_fullscreen()
            return True
        elif ev.type() == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            self.toggle()
            return True
        elif ev.type() == QEvent.MouseMove:
            self.controls.show()
            self._hide_timer.start(2500)
        return super().eventFilter(obj, ev)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
        else:
            self.showFullScreen()
            self._hide_timer.start(2500)

    def exit_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.controls.show()

    def next_episode(self):
        if not self.reported and self.on_watched:
            self.reported = True
            self.on_watched()
        cb = self.on_next
        self.close()
        if cb:
            cb()

    def closeEvent(self, ev):
        if self.on_position:
            self.on_position(self.player.position() / 1000, self.player.duration() / 1000)
        self.player.stop()
        super().closeEvent(ev)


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
