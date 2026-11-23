"""'Find subtitles online' dialog of the built-in player (Wizdom - Hebrew, OpenSubtitles - with a key)."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QSpinBox, QVBoxLayout)

import naming
import subtitles

_pool = ThreadPoolExecutor(max_workers=2)


class SubtitleSearchDialog(QDialog):
    """on_found(path) is called with the saved subtitle file."""

    def __init__(self, parent, video: Path, settings: dict, save_settings, on_found, imdb_hint: str | None = None):
        super().__init__(parent)
        self.video, self.settings, self.save_settings, self.on_found = video, settings, save_settings, on_found
        self.setWindowTitle("Find subtitles online")
        self.resize(640, 520)
        self._pending = []
        p = naming.parse_title(video.stem)
        v = QVBoxLayout(self)

        row = QHBoxLayout()
        row.addWidget(QLabel("Name"))
        self.name = QLineEdit(p["series"] or p["title"])
        self.name.returnPressed.connect(self.find_titles)
        row.addWidget(self.name, 1)
        row.addWidget(QLabel("Season"))
        self.season = QSpinBox()
        self.season.setRange(0, 99)
        self.season.setSpecialValueText("movie")
        self.season.setValue(p["season"] or 0)
        row.addWidget(self.season)
        row.addWidget(QLabel("Episode"))
        self.episode = QSpinBox()
        self.episode.setRange(0, 9999)
        self.episode.setSpecialValueText("-")
        self.episode.setValue(p["episode"] or 0)
        row.addWidget(self.episode)
        find = QPushButton("Find")
        find.clicked.connect(self.find_titles)
        row.addWidget(find)
        v.addLayout(row)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Title"))
        self.titles = QComboBox()
        self.titles.currentIndexChanged.connect(lambda _: self.search_subs())
        row2.addWidget(self.titles, 1)
        v.addLayout(row2)

        self.results = QListWidget()
        self.results.itemDoubleClicked.connect(lambda *_: self.download())
        v.addWidget(self.results, 1)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel("OpenSubtitles API key (optional)"))
        self.os_key = QLineEdit(settings.get("opensubtitles_api_key", ""))
        self.os_key.setPlaceholderText("adds English and other languages")
        self.os_key.setEchoMode(QLineEdit.Password)
        row3.addWidget(self.os_key, 1)
        v.addLayout(row3)

        self.note = QLabel("Hebrew subtitles from Wizdom. Double-click a version to use it.")
        self.note.setWordWrap(True)
        v.addWidget(self.note)
        bottom = QHBoxLayout()
        bottom.addStretch()
        self.get_btn = QPushButton("Download and use")
        self.get_btn.clicked.connect(self.download)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        bottom.addWidget(self.get_btn)
        bottom.addWidget(close)
        v.addLayout(bottom)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(100)
        if imdb_hint:
            self.titles.addItem(imdb_hint, {"imdb": imdb_hint, "title": imdb_hint, "kind": "series"})
        else:
            self.find_titles()

    # ------------------------------------------------------------------ background work
    def _run(self, fn, done):
        self._pending.append((_pool.submit(fn), done))

    def _poll(self):
        for fut, done in list(self._pending):
            if fut.done():
                self._pending.remove((fut, done))
                try:
                    done(fut.result(), None)
                except Exception as e:  # shown to the user
                    done(None, e)

    # ------------------------------------------------------------------ steps
    def find_titles(self):
        name = self.name.text().strip()
        if not name:
            return
        self.note.setText("Looking up the title…")
        self.titles.blockSignals(True)
        self.titles.clear()
        self.titles.blockSignals(False)
        movie = self.season.value() == 0

        def done(found, err):
            if err:
                self.note.setText(f"Title lookup failed: {err}")
                return
            found = sorted(found or [], key=lambda x: (x["kind"] != ("movie" if movie else "series")))
            self.titles.blockSignals(True)
            for f in found:
                self.titles.addItem(f"{f['title']} ({f.get('year') or '?'}) · {f['kind']}", f)
            self.titles.blockSignals(False)
            if found:
                self.search_subs()
            else:
                self.note.setText("Not found - try the English name.")
        tid = self.settings.get("trakt_client_id", "")
        self._run(lambda: subtitles.imdb_search(name, tid), done)

    def search_subs(self):
        t = self.titles.currentData()
        if not t:
            return
        self.results.clear()
        season = self.season.value() or None
        episode = self.episode.value() or None
        if t["kind"] == "movie":
            season = episode = None
        key = self.os_key.text().strip()
        if key != self.settings.get("opensubtitles_api_key", ""):
            self.settings["opensubtitles_api_key"] = key
            self.save_settings()
        self.note.setText("Searching subtitles…")

        def work():
            found, errors = [], []
            try:
                found += subtitles.wizdom_search(t["imdb"], season, episode)
            except Exception as e:
                errors.append(f"Wizdom: {e}")
            if key:
                try:
                    found += subtitles.opensubtitles_search(key, t["imdb"], season, episode)
                except Exception as e:
                    errors.append(f"OpenSubtitles: {e}")
            return subtitles.rank(found, self.video.name), errors

        def done(result, err):
            if err:
                self.note.setText(f"Search failed: {err}")
                return
            found, errors = result
            for r in found:
                it = QListWidgetItem(f"[{r['source']} · {r['lang']}]  {r['name']}")
                it.setData(Qt.UserRole, r)
                self.results.addItem(it)
            if found:
                self.results.setCurrentRow(0)
            msg = f"{len(found)} subtitle version(s). The first one matches the file name best." if found else \
                "No subtitles found for this episode."
            self.note.setText(msg + ("  " + "; ".join(errors) if errors else ""))
        self._run(work, done)

    def download(self):
        it = self.results.currentItem()
        if not it:
            return
        r = it.data(Qt.UserRole)
        key = self.os_key.text().strip()
        self.note.setText("Downloading…")

        def work():
            if r["source"] == "Wizdom":
                name, data = subtitles.wizdom_download(r["id"])
            else:
                name, data = subtitles.opensubtitles_download(key, r["id"])
            return subtitles.save_next_to(self.video, name, data, r["lang"] or "sub")

        def done(path, err):
            if err:
                self.note.setText(f"Download failed: {err}")
                return
            self.on_found(path)
            self.accept()
        self._run(work, done)
