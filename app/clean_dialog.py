"""Library → Clean space…: the watched videos on this PC, ticked by hand or with the quick buttons, deleted together
with their 4K copies and subtitles (clean_space.py). Nothing is ticked at the start."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QSpinBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

import clean_space as cs


def gb(n: int) -> str:
    return f"{n / 2**30:.1f} GB" if n >= 2**30 else f"{n / 2**20:.0f} MB"


class CleanDialog(QDialog):
    def __init__(self, window):
        super().__init__(window if hasattr(window, "windowTitle") else None)
        self.w = window
        self.setWindowTitle("Clean space")
        self.resize(980, 640)
        v = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        v.addWidget(self.info)

        def combo(row, options, tip):
            c = QComboBox()
            for text, value in options:
                c.addItem(text, value)
            c.setToolTip(tip)
            row.addWidget(c)
            return c
        r1 = QHBoxLayout()
        self.box = QLineEdit()
        self.box.setPlaceholderText("Show or movie")
        self.box.setClearButtonEnabled(True)
        r1.addWidget(self.box, 1)
        self.seen = combo(r1, [("Watched", True), ("Everything", False)], "Which videos the list shows")
        self.days = combo(r1, [("Any time", 0), ("Over a week ago", 7), ("Over a month ago", 30),
                               ("Over 3 months ago", 90)], "When it was watched")
        self.keep = combo(r1, [("Keep none", 0), ("Keep the last one", 1), ("Keep the last 2", 2),
                               ("Keep the last 3", 3)], "Leaves out the episodes of each show you watched last")
        v.addLayout(r1)
        r2 = QHBoxLayout()
        for text, fn in (("Select all", lambda: self.tick(lambda x, on: True)),
                         ("Select none", lambda: self.tick(lambda x, on: False)),
                         ("Invert", lambda: self.tick(lambda x, on: not on))):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, f=fn: f())
            r2.addWidget(b)
        r2.addSpacing(16)
        self.need = QSpinBox()
        self.need.setRange(1, 9999)
        self.need.setValue(20)
        self.need.setSuffix(" GB")
        b = QPushButton("Select enough to free")
        b.setToolTip("Ticks the ones watched longest ago, until that much comes free")
        b.clicked.connect(self._enough)
        r2.addWidget(b)
        r2.addWidget(self.need)
        r2.addStretch()
        v.addLayout(r2)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Video", "Size", "4K copies", "Watched"])
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.tree.itemChanged.connect(lambda *_: self._sum())
        v.addWidget(self.tree, 1)
        r3 = QHBoxLayout()
        self.sum = QLabel()
        r3.addWidget(self.sum, 1)
        self.what = combo(r3, [("Videos and their 4K copies", "all"), ("Only the 4K copies", "copies")], "What goes")
        self.where = combo(r3, [("To the Recycle Bin", False), ("Delete for good", True)],
                           "Recycle Bin: can be put back; the space comes free when you empty it")
        self.go = QPushButton("Delete")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self._delete)
        r3.addWidget(self.go)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        r3.addWidget(close)
        v.addLayout(r3)
        self.what.currentIndexChanged.connect(lambda *_: self.fill())
        for c in (self.seen, self.days, self.keep):
            c.currentIndexChanged.connect(lambda *_: self.fill())
        self.box.textChanged.connect(lambda *_: self.fill())
        self.load()

    def load(self, message: str = ""):
        self.entries = cs.scan(self.w.lib, self.w.m.items, cs.in_use(self.w))
        seen = [x for x in self.entries if x["watched"]]
        self.info.setText((message + "   " if message else "") +
                          f"{len(seen)} watched videos take {gb(sum(cs.total(x) for x in seen))}.   " +
                          "   ".join(f"{d['drive']} {gb(d['free'])} free of {gb(d['size'])}"
                                     for d in cs.drives(self.entries)))
        self.fill()

    def _rows(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for k in range(top.childCount()):
                yield top.child(k)

    def fill(self):
        """The list by the filters; what is still shown stays ticked."""
        ticked = {x["id"] for x in self.ticked()}
        text, what = self.box.text().strip().lower(), self.what.currentData()
        rows = [x for x in cs.pick(self.entries, self.seen.currentData(), self.days.currentData(), self.keep.currentData())
                if cs.total(x, what) and text in f"{x['show']} {x['label']} {x['path']}".lower()]
        self.tree.blockSignals(True)
        self.tree.clear()
        tops = {}
        for x in rows:
            top = tops.get(x["show"])
            if top is None:
                top = tops[x["show"]] = QTreeWidgetItem([x["show"]])
                f = top.font(0)
                f.setBold(True)
                top.setFont(0, f)
                top.setFlags(top.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                self.tree.addTopLevelItem(top)
            it = QTreeWidgetItem([x["label"] + ("   (in use now)" if x["busy"] else ""), gb(x["size"]),
                                  gb(sum(x["copies"].values())) if x["copies"] else "",
                                  time.strftime("%d/%m/%Y", time.localtime(x["at"])) if x["watched"] else "not watched"])
            it.setData(0, Qt.UserRole, x)
            it.setToolTip(0, x["path"])
            top.addChild(it)
            it.setFlags((it.flags() | Qt.ItemIsUserCheckable) if not x["busy"] else Qt.ItemIsSelectable)
            it.setCheckState(0, Qt.Checked if x["id"] in ticked and not x["busy"] else Qt.Unchecked)
        for name, top in tops.items():
            xs = [x for x in rows if x["show"] == name]
            top.setText(1, gb(sum(cs.total(x, what) for x in xs)))
            top.setExpanded(len(tops) <= 12 or bool(text))
        self.tree.blockSignals(False)
        self._sum()

    def ticked(self) -> list[dict]:
        return [it.data(0, Qt.UserRole) for it in self._rows() if it.checkState(0) == Qt.Checked]

    def tick(self, want):
        self.tree.blockSignals(True)
        for it in self._rows():
            x = it.data(0, Qt.UserRole)
            if not x["busy"]:
                it.setCheckState(0, Qt.Checked if want(x, it.checkState(0) == Qt.Checked) else Qt.Unchecked)
        self.tree.blockSignals(False)
        self._sum()
        self.tree.viewport().update()

    def _enough(self):
        ids = {x["id"] for x in cs.enough([it.data(0, Qt.UserRole) for it in self._rows()], self.need.value() * 2**30,
                                          self.what.currentData())}
        self.tick(lambda x, on: x["id"] in ids)

    def _sum(self):
        xs = self.ticked()
        size = sum(cs.total(x, self.what.currentData()) for x in xs)
        self.sum.setText(f"{len(xs)} selected - {gb(size)}" if xs else "Nothing selected")
        self.go.setEnabled(bool(xs))

    def _delete(self):
        xs, what, forever = self.ticked(), self.what.currentData(), self.where.currentData()
        new = sum(1 for x in xs if not x["watched"])
        text = (f"{'Delete for good' if forever else 'Move to the Recycle Bin'}: "
                f"{'the 4K copies of ' if what == 'copies' else ''}{len(xs)} video{'s' if len(xs) != 1 else ''} "
                f"({gb(sum(cs.total(x, what) for x in xs))})?")
        if new:
            text += f"\n\n{new} of them you haven't watched yet."
        text += "\n\nThis can't be undone." if forever else "\n\nThe space comes free when you empty the Recycle Bin."
        if QMessageBox.question(self, "Clean space", text, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        self.setCursor(Qt.WaitCursor)
        try:
            # (what's in use may have changed while the window was open)
            busy = cs.in_use(self.w)
            r = cs.delete([{**x, "busy": cs._key(x["path"]) in busy} for x in xs], what, forever)
            cs.forget(self.w.lib)
        finally:
            self.unsetCursor()
        msg = f"{'Deleted' if forever else 'Moved to the Recycle Bin'}: {r['deleted']} ({gb(r['freed'])})."
        if r["failed"]:
            msg += f" {len(r['failed'])} not: " + "; ".join(f"{f['label']} ({f['why']})" for f in r["failed"][:3]) + "."
        self.load(msg)


def open_clean(window):
    CleanDialog(window).exec()
