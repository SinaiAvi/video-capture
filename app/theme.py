"""Colors, stylesheet and icons for the Qt interface (dark and light themes)."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap

DARK = {
    "bg": "#0f1116", "side": "#13161d", "surface": "#181b23", "surface2": "#20242e", "hover": "#262b37",
    "border": "#2b303c", "text": "#e7e9ef", "muted": "#8a92a6", "accent": "#7c8cff", "accent_hover": "#93a1ff",
    "accent_text": "#0f1116", "success": "#34d399", "warn": "#fbbf24", "danger": "#f87171", "info": "#60a5fa",
    "selection": "#2a3150", "track": "#262b37",
}
LIGHT = {
    "bg": "#f4f6fb", "side": "#eceff6", "surface": "#ffffff", "surface2": "#f1f3f8", "hover": "#e7eaf3",
    "border": "#dde1ea", "text": "#1c2030", "muted": "#687089", "accent": "#4f63e6", "accent_hover": "#3f52d4",
    "accent_text": "#ffffff", "success": "#0f9d6b", "warn": "#c27c0e", "danger": "#d93838", "info": "#2563eb",
    "selection": "#dfe5ff", "track": "#e6e9f1",
}

# Glyphs of Windows' built-in icon font (Segoe Fluent Icons on Win 11, MDL2 Assets on Win 10)
ICONS = {
    "video": "", "link": "", "download": "", "check": "", "settings": "",
    "pause": "", "play": "", "folder": "", "info": "", "copy": "",
    "refresh": "", "delete": "", "clear": "", "warning": "", "plug": "",
    "clock": "", "speed": "", "up": "", "down": "",
    # Library / player
    "home": "", "stats": "",
    "library": "", "add": "", "minus": "", "globe": "", "edit": "",
    "user": "", "sync": "", "next": "", "prev": "", "fullscreen": "",
    "search": "",
    "subtitles": "", "volume": "", "mute": "", "audio": "",
}


def icon_font_family() -> str:
    families = set(QFontDatabase.families())
    for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if f in families:
            return f
    return "Segoe UI Symbol"


def icon(name: str, color: str, size: int = 18) -> QIcon:
    """Render an icon-font glyph into a QIcon (crisp on high-DPI screens)."""
    scale = 2
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    f = QFont(icon_font_family())
    f.setPixelSize(int(size * scale * 0.78))
    p.setFont(f)
    p.setPen(QColor(color))
    p.drawText(QRectF(0, 0, size * scale, size * scale), Qt.AlignCenter, ICONS.get(name, name))
    p.end()
    pm.setDevicePixelRatio(scale)
    return QIcon(pm)


def app_pixmap(size: int = 256) -> QPixmap:
    """The app icon: a rounded gradient tile with a white video-camera glyph."""
    from PySide6.QtGui import QLinearGradient, QPainterPath
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0, QColor("#7c8cff"))
    grad.setColorAt(1, QColor("#a855f7"))
    path = QPainterPath()
    m = size * 0.04
    path.addRoundedRect(QRectF(m, m, size - 2 * m, size - 2 * m), size * 0.22, size * 0.22)
    p.fillPath(path, grad)
    f = QFont(icon_font_family())
    f.setPixelSize(int(size * 0.52))
    f.setStyleStrategy(QFont.NoSubpixelAntialias)   # (no colour fringes on the small icons)
    p.setFont(f)
    p.setPen(QColor("#ffffff"))
    p.drawText(QRectF(0, size * 0.02, size, size), Qt.AlignCenter, ICONS["video"])
    p.end()
    return pm


ICON_SIZES = (16, 20, 24, 28, 32, 40, 48, 60, 64, 72, 96, 128, 256)   # 100 % ... 300 % screens


def app_icon() -> QIcon:
    ic = QIcon()
    for s in ICON_SIZES:
        ic.addPixmap(app_pixmap(s))
    return ic


def save_app_ico(path) -> bool:
    """The app's symbol as one .ico with every size drawn on its own (Qt writes one size per file: those are joined).
    Windows shrinking a single big picture - or stretching a 16 px one - looked blurry."""
    import os
    import struct
    from PySide6.QtCore import QBuffer, QIODevice
    heads, datas = [], []
    for s in ICON_SIZES:
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        if not app_pixmap(s).save(buf, "ICO"):
            return False
        b = bytes(buf.data())
        heads.append(b[6:14])                     # width, height, colours, planes, bits
        datas.append(b[struct.unpack_from("<I", b, 18)[0]:])
    out = struct.pack("<HHH", 0, 1, len(heads))
    at = 6 + 16 * len(heads)
    for h, d in zip(heads, datas):
        out += h + struct.pack("<II", len(d), at)
        at += len(d)
    tmp = str(path) + ".tmp"
    with open(tmp, "wb") as f:
        f.write(out + b"".join(datas))
    os.replace(tmp, path)
    return True


# Small shapes for the stylesheet (checkmark, + / -, chevrons), drawn with lines - not from the icon
# font, which isn't available everywhere (an image cached without it showed an empty box for good).
SHAPES = {
    "check": [[(0.18, 0.53), (0.42, 0.76), (0.84, 0.28)]],
    "plus": [[(0.2, 0.5), (0.8, 0.5)], [(0.5, 0.2), (0.5, 0.8)]],
    "minus": [[(0.2, 0.5), (0.8, 0.5)]],
    "down": [[(0.22, 0.36), (0.5, 0.66), (0.78, 0.36)]],
    "right": [[(0.36, 0.22), (0.66, 0.5), (0.36, 0.78)]],
}


def shape_pixmap(kind: str, color: str, size: int, scale: int = 1, width: float = 1.8) -> QPixmap:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPen
    n = size * scale
    pm = QPixmap(n, n)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), width * scale)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    for line in SHAPES[kind]:
        p.drawPolyline([QPointF(x * n, y * n) for x, y in line])
    p.end()
    return pm


def shape_image(kind: str, color: str, size: int, width: float = 1.8) -> str:
    """The shape saved as PNG files at 1x, 2x and 3x (Qt picks the one for the screen's scaling)."""
    from paths import DATA_DIR
    cache = DATA_DIR / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    base = cache / f"shape2_{kind}_{color.lstrip('#')}_{size}"
    for scale, suffix in ((1, ""), (2, "@2x"), (3, "@3x")):
        f = base.with_name(base.name + suffix + ".png")
        if not f.exists():
            shape_pixmap(kind, color, size, scale, width).save(str(f))
    return base.with_suffix(".png").as_posix()


def palette(c: dict):
    """A full Qt palette from the theme colors. Fusion otherwise takes its colors from Windows' own light/dark
    setting, so with Windows in light mode every area the stylesheet doesn't paint (scroll areas, dialogs,
    menus) turned light grey under the dark theme's light text."""
    from PySide6.QtGui import QPalette
    pal = QPalette()
    roles = {
        QPalette.Window: c["bg"], QPalette.WindowText: c["text"], QPalette.Base: c["surface"],
        QPalette.AlternateBase: c["surface2"], QPalette.ToolTipBase: c["surface2"], QPalette.ToolTipText: c["text"],
        QPalette.PlaceholderText: c["muted"], QPalette.Text: c["text"], QPalette.Button: c["surface2"],
        QPalette.ButtonText: c["text"], QPalette.BrightText: c["danger"], QPalette.Highlight: c["accent"],
        QPalette.HighlightedText: c["accent_text"], QPalette.Link: c["accent"], QPalette.LinkVisited: c["accent"],
        QPalette.Light: c["hover"], QPalette.Midlight: c["surface2"], QPalette.Mid: c["border"],
        QPalette.Dark: c["side"], QPalette.Shadow: "#000000",
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(c["muted"]))
    return pal


def stylesheet(c: dict) -> str:
    check = shape_image("check", c["accent_text"], 14, 2.2)
    plus, minus = shape_image("plus", c["text"], 12), shape_image("minus", c["text"], 12)
    down = shape_image("down", c["muted"], 12)
    b_open, b_closed = shape_image("down", c["muted"], 14, 1.6), shape_image("right", c["muted"], 14, 1.6)
    return f"""
    * {{ font-family: "Segoe UI Variable Text", "Segoe UI"; font-size: 10pt; color: {c['text']}; }}
    QMainWindow, QDialog {{ background: {c['bg']}; }}
    QWidget#content {{ background: {c['bg']}; }}
    QWidget#sidebar {{ background: {c['side']}; border-right: 1px solid {c['border']}; }}
    QLabel#appName {{ font-size: 13pt; font-weight: 600; }}
    QLabel#pageTitle {{ font-size: 20pt; font-weight: 600; }}
    QLabel#muted, QLabel#subtitle {{ color: {c['muted']}; }}
    QLabel#sectionTitle {{ font-size: 11pt; font-weight: 600; }}
    QLabel#dialogTitle {{ font-size: 14pt; font-weight: 600; }}
    QLabel#chip {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 10px;
                  padding: 2px 10px; color: {c['muted']}; }}
    QFrame#banner_info {{ background: {c['surface2']}; border-left: 3px solid {c['info']}; border-radius: 6px; }}
    QFrame#banner_warn {{ background: {c['surface2']}; border-left: 3px solid {c['warn']}; border-radius: 6px; }}
    QFrame#banner_danger {{ background: {c['surface2']}; border-left: 3px solid {c['danger']}; border-radius: 6px; }}
    QFrame[class="banner"] QLabel {{ background: transparent; }}
    QLabel#emptyTitle {{ font-size: 14pt; font-weight: 600; color: {c['muted']}; }}
    QLabel#emptyText {{ color: {c['muted']}; }}
    QLabel#badge {{ background: {c['surface2']}; border-radius: 10px; padding: 0px 8px; color: {c['muted']};
                   font-size: 9pt; min-width: 8px; }}
    QLabel#statusPill {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 12px;
                        padding: 4px 10px; color: {c['muted']}; font-size: 9pt; }}

    QPushButton#nav {{ text-align: left; border: none; border-radius: 8px; padding: 9px 10px; background: transparent; }}
    QPushButton#nav:hover {{ background: {c['hover']}; }}
    QPushButton#nav:checked {{ background: {c['selection']}; }}

    QPushButton {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 8px;
                  padding: 7px 14px; }}
    QPushButton:hover {{ background: {c['hover']}; }}
    QPushButton:pressed {{ background: {c['border']}; }}
    QPushButton:disabled {{ color: {c['muted']}; background: {c['surface']}; }}
    QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; border: none; font-weight: 600; }}
    QPushButton#primary:hover {{ background: {c['accent_hover']}; }}
    QPushButton#primary:disabled {{ background: {c['border']}; color: {c['muted']}; }}
    QPushButton#danger {{ color: {c['danger']}; }}
    QToolButton#action {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 6px 10px; }}
    QToolButton#action:hover {{ background: {c['hover']}; border-color: {c['border']}; }}
    QToolButton#action:disabled {{ color: {c['muted']}; }}

    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTimeEdit {{
        background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px; padding: 6px 8px;
        selection-background-color: {c['accent']}; selection-color: {c['accent_text']}; }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTimeEdit:focus {{
        border: 1px solid {c['accent']}; }}
    QComboBox::drop-down {{ border: none; width: 24px; }}
    QComboBox QAbstractItemView {{ background: {c['surface']}; border: 1px solid {c['border']};
        selection-background-color: {c['selection']}; selection-color: {c['text']}; outline: 0; padding: 4px; }}
    QComboBox:disabled, QLineEdit:disabled {{ color: {c['muted']}; }}
    QCheckBox {{ spacing: 8px; }}
    QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid {c['border']};
                           background: {c['surface']}; }}
    QCheckBox::indicator:hover {{ border-color: {c['accent']}; }}
    QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; image: url("{check}"); }}
    QCheckBox::indicator:checked:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
    QCheckBox::indicator:disabled {{ background: {c['surface2']}; border-color: {c['border']}; }}
    QAbstractSpinBox {{ padding-right: 26px; }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ subcontrol-origin: border; width: 24px;
        border: none; background: transparent; margin-right: 2px; }}
    QAbstractSpinBox::up-button {{ subcontrol-position: top right; margin-top: 3px; }}
    QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; margin-bottom: 3px; }}
    QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {c['hover']};
        border-radius: 4px; }}
    QAbstractSpinBox::up-button:pressed, QAbstractSpinBox::down-button:pressed {{ background: {c['border']}; }}
    QAbstractSpinBox::up-arrow {{ image: url("{plus}"); width: 12px; height: 12px; }}
    QAbstractSpinBox::down-arrow {{ image: url("{minus}"); width: 12px; height: 12px; }}
    QAbstractSpinBox::up-arrow:disabled, QAbstractSpinBox::up-arrow:off,
    QAbstractSpinBox::down-arrow:disabled, QAbstractSpinBox::down-arrow:off {{ image: none; }}
    QComboBox::down-arrow {{ image: url("{down}"); width: 12px; height: 12px; }}
    QCheckBox:disabled {{ color: {c['muted']}; }}

    QFrame#card {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px; }}
    QFrame#line {{ background: {c['border']}; max-height: 1px; min-height: 1px; border: none; }}

    QTreeWidget {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px;
                  alternate-background-color: {c['surface']}; outline: 0; padding: 4px; }}
    QTreeWidget::item {{ height: 34px; border: none; }}
    QTreeWidget::item:hover {{ background: {c['hover']}; }}
    QTreeWidget::item:selected {{ background: {c['selection']}; color: {c['text']}; }}
    QTreeWidget::branch {{ background: transparent; }}
    QTreeView::branch:has-children:closed {{ image: url("{b_closed}"); }}
    QTreeView::branch:has-children:open {{ image: url("{b_open}"); }}
    QHeaderView::section {{ background: {c['surface']}; color: {c['muted']}; border: none;
        border-bottom: 1px solid {c['border']}; padding: 8px 6px; font-weight: 600; font-size: 9pt; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px; }}
    QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 4px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: {c['muted']}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 4px; }}
    QScrollBar::handle:horizontal {{ background: {c['border']}; border-radius: 4px; min-width: 30px; }}
    QMenu {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px; padding: 6px; }}
    QMenu::item {{ padding: 7px 24px 7px 10px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {c['hover']}; }}
    QMenu::separator {{ height: 1px; background: {c['border']}; margin: 4px 6px; }}
    QToolTip {{ background: {c['surface2']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 6px;
               border-radius: 6px; }}
    QPlainTextEdit {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px;
        font-family: "Cascadia Mono", Consolas; font-size: 9.5pt; padding: 8px; }}
    QMessageBox {{ background: {c['bg']}; }}
    """
