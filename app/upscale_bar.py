"""4K copies being made, at the bottom of the main window (hidden when none): the running one's name, a progress
bar, speed and time left, how many more are waiting, Pause / Go on, Cancel and "All 4K files…" (the list with
every job in the Better picture window)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton

import upscale


class UpscaleBar(QFrame):
    def __init__(self, window):
        super().__init__()
        self.w = window
        self.setObjectName("card")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 6, 8, 6)
        self.label = QLabel()
        self.label.setTextFormat(Qt.PlainText)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setMinimumWidth(160)
        self.info = QLabel()
        self.info.setObjectName("muted")
        self.pause = QPushButton("Pause")
        self.cancel = QPushButton("Cancel")
        self.all = QPushButton("All 4K files…")
        self.pause.clicked.connect(self._toggle)
        self.cancel.clicked.connect(self._cancel)
        self.all.clicked.connect(self._open_list)
        h.addWidget(self.label, 2)
        h.addWidget(self.bar, 1)
        h.addWidget(self.info)
        for b in (self.pause, self.cancel, self.all):
            b.setCursor(Qt.PointingHandCursor)
            h.addWidget(b)
        self.job = None
        self.hide()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)

    def _current(self):
        js = upscale._jobs
        if js is None:
            return None, []
        live = [j for j in js.jobs if j["status"] in ("running", "queued", "paused", "failed")]
        run = next((j for j in live if j["status"] == "running"), None) or (live[0] if live else None)
        return run, live

    def refresh(self):
        j, live = self._current()
        self.job = j
        if j is None:
            self.hide()
            return
        st, done, total, fps = j["status"], j.get("done", 0), j.get("total", 0), j.get("fps", 0.0)
        eng = {"fast": "Fast", "best": "Best", "smooth": f"4K {round(j.get('out_fps') or 144)}, smooth",
               "smooth_best": f"4K {round(j.get('out_fps') or 144)} Best, smooth"}.get(
            j["engine"], j["engine"])
        self.label.setText(f"4K copy ({eng}): {Path(j['src']).stem}")
        self.bar.setValue(int(1000 * done / total) if total else 0)
        bits = []
        if st == "running":
            bits.append(f"{100 * done / total:.0f}%" if total else "starting")
            if fps and total:
                bits.append(f"{fps:.1f} frames/s · {upscale.nice_time((total - done) / fps)} left")
        elif st == "paused":
            bits.append("paused" + (f" at {100 * done / total:.0f}%" if total else ""))
        elif st == "failed":
            bits.append("failed: " + (j.get("error") or "")[:80])
        else:
            bits.append("waiting")
        more = len(live) - 1
        if more > 0:
            bits.append(f"+{more} more")
        self.info.setText("  ·  ".join(bits))
        self.info.setToolTip(j.get("gpu") or upscale.gpu_text(upscale.chosen_gpu(self.w.m.settings)))
        self.pause.setText("Go on" if st in ("paused", "failed") else "Pause")
        self.show()

    def _toggle(self):
        if self.job is None:
            return
        js = upscale.jobs(self.w.m.settings, self.w.m.save_settings)
        (js.resume if self.job["status"] in ("paused", "failed") else js.pause)(self.job["id"])
        self.refresh()

    def _cancel(self):
        if self.job is None:
            return
        upscale.jobs(self.w.m.settings, self.w.m.save_settings).cancel(self.job["id"])
        self.w.status(f"4K copy cancelled: {Path(self.job['src']).stem}")
        self.refresh()

    def _open_list(self):
        import upscale_dialog
        src = self.job["src"] if self.job else ""
        upscale_dialog.UpscaleDialog(self.w, source=src, settings=self.w.m.settings,
                                     save_settings=self.w.m.save_settings, colors=self.w.colors).exec()
