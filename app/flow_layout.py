"""A layout that puts its widgets in a row and wraps to the next line when the window is narrower - so a bar of
buttons never forces a window to stay wide (the main window and the player could not be made smaller than
the whole screen because of their button rows).

FlowLayout(parent, spacing=6). addWidget(w) / addStretch() (a stretch = the rest of the line is empty: what comes
after it is pushed to the right end of the same line, like QHBoxLayout.addStretch, when it fits)."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QSizePolicy, QSpacerItem, QWidget, QWidgetItem


class FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, spacing: int = 6, vspacing: int | None = None):
        super().__init__(parent)
        self._items = []
        self._h = spacing
        self._v = spacing if vspacing is None else vspacing
        self.setContentsMargins(0, 0, 0, 0)

    # ------------------------------------------------------------------ QLayout
    def addItem(self, item):
        self._items.append(item)

    def addWidget(self, w, stretch: int = 0, alignment=None):   # (QHBoxLayout-like signature)
        self.addChildWidget(w)
        self.addItem(QWidgetItem(w))

    def addStretch(self, stretch: int = 0):
        self.addItem(QSpacerItem(0, 0, QSizePolicy.Expanding, QSizePolicy.Minimum))

    def addSpacing(self, n: int):
        self.addItem(QSpacerItem(n, 0, QSizePolicy.Fixed, QSizePolicy.Minimum))

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do(QRect(0, 0, width, 0), test=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, test=False)

    def sizeHint(self):
        """One line with everything (what the bar would like)."""
        w = h = 0
        for it in self._visible():
            s = it.sizeHint()
            w += s.width() + self._h
            h = max(h, s.height())
        m = self.contentsMargins()
        return QSize(max(0, w - self._h) + m.left() + m.right(), h + m.top() + m.bottom())

    def minimumSize(self):
        """Only the widest single widget: everything else can go to the next line."""
        s = QSize()
        for it in self._visible():
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    # ------------------------------------------------------------------ placing
    def _visible(self):
        return [it for it in self._items if not (it.widget() and it.widget().isHidden())]

    def _do(self, rect: QRect, test: bool) -> int:
        m = self.contentsMargins()
        r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        lines, line, lw = [], [], 0
        for it in self._visible():
            spacer = it.widget() is None and it.spacerItem() is not None and it.sizeHint().width() == 0
            w = 0 if spacer else it.sizeHint().width()
            if line and not spacer and lw + self._h + w > r.width():
                lines.append(line)
                line, lw = [], 0
            line.append((it, w, spacer))
            lw += (self._h if len(line) > 1 else 0) + w
        if line:
            lines.append(line)
        y = r.y()
        for line in lines:
            h = max((it.sizeHint().height() for it, _, sp in line if not sp), default=0)
            if not test:
                used = sum(w for _, w, sp in line if not sp) + self._h * max(0, len([1 for x in line if not x[2]]) - 1)
                spacers = sum(1 for x in line if x[2])
                extra = max(0, r.width() - used) // spacers if spacers else 0
                x = r.x()
                first = True
                for it, w, sp in line:
                    if sp:
                        x += extra
                        continue
                    if not first:
                        x += self._h
                    first = False
                    ih = it.sizeHint().height()
                    it.setGeometry(QRect(QPoint(x, y + (h - ih) // 2), QSize(w, ih)))
                    x += w
            y += h + self._v
        return max(0, y - self._v - r.y()) + m.top() + m.bottom()
