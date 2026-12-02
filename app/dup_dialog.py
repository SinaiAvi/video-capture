"""Library → Find duplicates…: groups of the same episode / movie on this PC. The biggest file of each group is kept
(unticked); ticked ones go to the Recycle Bin."""

from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

import dup_scan


def _mb(n: int) -> str:
    return f"{n / 2**30:.2f} GB" if n >= 2**30 else f"{n / 2**20:.0f} MB"


class DuplicatesDialog(QDialog):
    def __init__(self, parent, groups: list[dict], on_removed=None):
        super().__init__(parent)
        self.groups, self.on_removed = groups, on_removed
        self.setWindowTitle("Duplicate videos")
        self.resize(900, 560)
        v = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "Size", "Saved", "Folder"])
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(3, QHeaderView.Interactive)
        v.addWidget(self.tree, 1)
        row = QHBoxLayout()
        row.addStretch()
        self.go = QPushButton("Move ticked to the Recycle Bin")
        self.go.clicked.connect(self._remove)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(self.go)
        row.addWidget(close)
        v.addLayout(row)
        self.fill()

    def fill(self):
        self.tree.clear()
        extra = 0
        for g in self.groups:
            top = QTreeWidgetItem(["‎" + g["label"], f"{len(g['files'])} files", "", ""])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            self.tree.addTopLevelItem(top)
            for x in g["files"]:
                it = QTreeWidgetItem(["‎" + os.path.basename(x["path"]) + ("   (kept)" if x["keep"] else ""),
                                      _mb(x["size"]), time.strftime("%d/%m/%Y", time.localtime(x["mtime"])),
                                      os.path.dirname(x["path"])])
                it.setData(0, Qt.UserRole, x["path"])
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Unchecked if x["keep"] else Qt.Checked)
                it.setToolTip(0, x["path"])
                top.addChild(it)
                if not x["keep"]:
                    extra += x["size"]
            top.setExpanded(True)
        self.info.setText(
            f"{len(self.groups)} episodes / movies are saved more than once - {_mb(extra)} could be freed. The "
            "biggest file of each is kept (usually the better copy); untick or tick to choose. 4K copies don't count."
            if self.groups else "No duplicates found.")
        self.go.setEnabled(bool(self.groups))

    def _ticked(self) -> list[str]:
        out = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            kids = [top.child(k) for k in range(top.childCount())]
            ticked = [c for c in kids if c.checkState(0) == Qt.Checked]
            if len(ticked) == len(kids):   # never every copy of something
                continue
            out += [c.data(0, Qt.UserRole) for c in ticked]
        return out

    def _remove(self):
        paths = self._ticked()
        if not paths:
            QMessageBox.information(self, "Duplicate videos", "Nothing ticked (a group with every file ticked is "
                                                              "skipped - one copy always stays).")
            return
        size = sum(os.path.getsize(p) for p in paths if os.path.exists(p))
        if QMessageBox.question(self, "Duplicate videos", f"Move {len(paths)} files ({_mb(size)}) to the Recycle "
                                                          "Bin? You can put them back from there.") != QMessageBox.Yes:
            return
        failed = dup_scan.to_recycle_bin(paths)
        gone = set(paths) - set(failed)
        for g in self.groups:
            g["files"] = [x for x in g["files"] if x["path"] not in gone]
        self.groups = [g for g in self.groups if len(g["files"]) > 1]
        self.fill()
        self.info.setText(f"Moved {len(gone)} files to the Recycle Bin." +
                          (f" {len(failed)} couldn't be moved (in use?)." if failed else "") + "  " + self.info.text())
        if self.on_removed:
            self.on_removed()


def open_duplicates(window):
    from anilist import title_of
    lib = window.lib
    files = list(lib.local_files)
    try:   # downloads that aren't in a library folder
        for mid, eps in lib.downloaded(window.m.items).items():
            for ep, path in eps.items():
                if path and os.path.exists(path):
                    st = os.stat(path)
                    files.append({"path": path, "size": st.st_size, "mtime": st.st_mtime})
    except Exception:   # noqa: BLE001
        pass
    groups = dup_scan.find(files, lib.file_episode, lambda mid: title_of(lib.media_for(mid) or {}))
    d = DuplicatesDialog(window, groups, on_removed=lib.rescan)
    d.exec()
