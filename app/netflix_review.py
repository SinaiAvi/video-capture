"""Netflix watches waiting for your OK (Settings → Accounts → Netflix: "Ask me first"): each row says where it would
go (AniList: up to that episode / Trakt: that episode or movie, with when it was watched). Tick and Send, or Leave out
(never sent; still in the watch log and the Library's Netflix lists)."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout)


class NetflixReview(QDialog):
    def __init__(self, parent, lib):
        super().__init__(parent)
        self.lib = lib
        self.setWindowTitle("Netflix watches to send")
        self.resize(720, 520)
        v = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["What", "To", "Watched"])
        self.tree.setRootIsDecorated(False)
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        v.addWidget(self.tree, 1)
        row = QHBoxLayout()
        for text, fn in (("Tick all", lambda: self._tick(True)), ("Untick all", lambda: self._tick(False))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        self.send = QPushButton("Send ticked")
        self.send.setDefault(True)
        self.drop = QPushButton("Leave ticked out")
        close = QPushButton("Close")
        self.send.clicked.connect(lambda: self._done(True))
        self.drop.clicked.connect(lambda: self._done(False))
        close.clicked.connect(self.accept)
        for b in (self.send, self.drop, close):
            row.addWidget(b)
        v.addLayout(row)
        self.result_text = ""
        self.fill()

    def fill(self):
        self.tree.clear()
        for i, r in enumerate(self.lib.netflix_review):
            if r["to"] == "AniList":
                what, to = f"{r['label']}", f"AniList: up to episode {r['ep']}"
                when = ""
            else:
                m = r["mark"]
                what, to = r["label"], "Trakt"
                at = m.get("at") or 0
                at = at / 1000 if at > 1e11 else at
                when = time.strftime("%d/%m/%Y", time.localtime(at)) if at else ""
            it = QTreeWidgetItem(["‎" + what, to, when])
            it.setData(0, Qt.UserRole, i)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Checked)
            self.tree.addTopLevelItem(it)
        n = len(self.lib.netflix_review)
        self.info.setText(f"{n} Netflix watches haven't been sent to AniList / Trakt yet." if n else
                          "Nothing waiting - every Netflix watch was sent or left out.")
        self.send.setEnabled(bool(n))
        self.drop.setEnabled(bool(n))

    def _tick(self, on: bool):
        for k in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(k).setCheckState(0, Qt.Checked if on else Qt.Unchecked)

    def _ticked(self) -> list[int]:
        out = []
        for k in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(k)
            if it.checkState(0) == Qt.Checked:
                out.append(it.data(0, Qt.UserRole))
        return out

    def _done(self, send: bool):
        ticked = self._ticked()
        if not ticked:
            return
        self.result_text = self.lib.netflix_review_done(ticked if send else [], [] if send else ticked)
        self.info.setText(self.result_text)
        self.fill()
        if self.lib.netflix_review:
            self.info.setText(self.result_text + f" · {len(self.lib.netflix_review)} still waiting")


def open_review(parent, lib) -> str:
    d = NetflixReview(parent, lib)
    d.exec()
    return d.result_text
