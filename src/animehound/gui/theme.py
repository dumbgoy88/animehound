"""Archive club — Qt palette, stationery-style controls and navigation glyphs."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

PINK, MINT, LAV, PEACH, SKY = "#ffacce", "#97e5ce", "#c9b4ff", "#ffcb99", "#a9d9ff"
BG, BG2, BG3, FG, MUTED = "#1c192b", "#262239", "#37304e", "#fff4ed", "#bcb3d3"
EDGE, SELECTED = "#524765", "#583854"

# Matched 24-unit drawings, independent of the desktop's emoji font and icon set.
PATHS = {
    "home": "M3 11 12 3 21 11M5 10V21H10V15H14V21H19V10",
    "books": "M3 4H8V20H3ZM8 6H13V20H8ZM14 5L18 4 22 19 18 20ZM4 9H7M9 16H12",
    "inbox": "M8 6H5L2 15V20H22V15L19 6H16M2 15H8L10 17H14L16 15H22M12 2V12M8 8L12 12 16 8",
    "search": "M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10M15 15L21 21M7 10L9 12 13 8",
    "folder": "M2 19V5H9L12 8H21V19ZM2 11H21",
    "copy": "M8 8H21V21H8ZM4 16H3V3H16V4M17 14A3 3 0 1 1 11 14A3 3 0 1 1 17 14",
    "check": "M20 11A9 9 0 1 1 14 4M8 11L12 15 21 4",
    "tag": "M3 3H12L22 13 13 22 3 12ZM8 7V8",
    "heart": "M12 20C-9 7 8 -1 12 8C16 -1 33 7 12 20Z",
    "stars": "M10 3Q9 11 2 12Q9 13 10 21Q11 13 18 12Q11 11 10 3ZM19 2V8M16 5H22M19 17V21M17 19H21",
    "dice": "M5 3H19Q21 3 21 5V19Q21 21 19 21H5Q3 21 3 19V5Q3 3 5 3ZM8 8V8.5M16 16V16.5M12 12V12.5",
    "bookmark": "M6 3H18V21L12 16 6 21Z",
    "reject": "M21 12A9 9 0 1 1 3 12A9 9 0 1 1 21 12M6 6L18 18",
    "magnet": "M4 4H9V13A3 3 0 1 0 15 13V4H20V13A8 8 0 1 1 4 13ZM4 8H9M15 8H20",
    "web": "M21 12A9 9 0 1 1 3 12A9 9 0 1 1 21 12M3 12H21M12 3Q4 12 12 21Q20 12 12 3",
    "clock": "M4 9A9 9 0 1 1 4 16M3 4V10H9M12 7V13L16 15",
    "settings": "M3 6H7M11 6H21M3 12H13M17 12H21M3 18H7M11 18H21M7 4H11V8H7ZM13 10H17V14H13ZM7 16H11V20H7Z",
}


def nav_icon(name: str) -> QIcon:
    icon = QIcon()
    for mode, color in ((QIcon.Normal, LAV), (QIcon.Selected, PINK)):
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path fill="none" stroke="{color}" stroke-width="1.8" stroke-linejoin="round" '
               f'stroke-linecap="round" d="{PATHS[name]}"/></svg>')
        pm = QPixmap(48, 48)
        pm.fill(Qt.transparent)
        with QPainter(pm) as painter:
            QSvgRenderer(svg.encode()).render(painter)
        pm.setDevicePixelRatio(2)
        icon.addPixmap(pm, mode)
    return icon


def stylesheet(accent: str = PINK) -> str:
    return f"""
    QWidget {{ background: {BG}; color: {FG}; font-size: 10.5pt;
        selection-color: {FG}; selection-background-color: {SELECTED}; }}
    QMainWindow::separator, QSplitter::handle {{ background: {BG3}; width: 2px; }}
    QWidget#rail, QWidget#companion, QLabel#portrait {{ background: {BG2}; }}
    QLabel#speech {{ background: {BG3}; color: {FG}; border: 1px solid {EDGE};
        border-radius: 8px; padding: 6px; }}
    QListWidget#nav {{ background: {BG2}; border: none; padding: 4px 6px; outline: none; }}
    QListWidget#nav::item {{ padding: 6px; border-left: 3px solid transparent; margin: 1px 0; }}
    QListWidget#nav::item:hover {{ background: {BG3}; }}
    QListWidget#nav::item:selected {{ background: {SELECTED}; border-left-color: {accent}; color: {FG}; }}
    QListWidget#nav::item:selected:focus {{ color: {accent}; }}
    QTableView, QTreeWidget, QListView, QTextBrowser, QPlainTextEdit, QTextEdit {{
        background: {BG2}; border: 1px solid {EDGE}; border-radius: 5px;
        gridline-color: {BG3}; alternate-background-color: #221e32; }}
    QTableView:focus, QTreeWidget:focus, QPlainTextEdit:focus {{ border-color: {LAV}; }}
    QHeaderView::section, QTableCornerButton::section {{ background: {BG3}; color: {LAV}; border: none;
        padding: 4px 6px; font-weight: bold; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {BG2}; border: 1px solid {EDGE};
        border-radius: 5px; padding: 4px 8px; }}
    QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus {{ border-color: {accent}; }}
    QPushButton, QToolButton {{ background: {BG3}; border: 1px solid {EDGE}; border-radius: 5px; padding: 5px 11px; }}
    QPushButton:hover, QToolButton:hover, QPushButton:focus, QToolButton:focus {{ border-color: {accent}; }}
    QPushButton#primary, QPushButton#danger {{ background: {accent}; color: {BG}; font-weight: bold; }}
    QPushButton#danger {{ background: #ff9098; }}
    QPushButton#primary:hover, QPushButton#danger:hover {{ border-color: {FG}; }}
    QPushButton:pressed, QToolButton:pressed {{ background: {SELECTED}; }}
    QPushButton:disabled, QToolButton:disabled {{ color: #998fa9; background: {BG2}; }}
    QLabel#h1 {{ font-size: 18pt; font-weight: bold; color: {accent}; }}
    QLabel#muted {{ color: {MUTED}; }}
    QLabel#card {{ background: {BG2}; border: 1px solid {EDGE}; border-top: 3px solid {LAV};
        border-radius: 6px; padding: 12px; }}
    QProgressBar {{ background: {BG2}; border: 1px solid {EDGE}; border-radius: 4px; text-align: center; }}
    QProgressBar::chunk {{ background: {SELECTED}; border-bottom: 3px solid {MINT}; }}
    QTabWidget::pane {{ border: 1px solid {EDGE}; }}
    QTabBar::tab {{ background: {BG2}; padding: 6px 12px; border-bottom: 2px solid transparent; }}
    QTabBar::tab:selected {{ background: {BG3}; color: {accent}; border-bottom-color: {accent}; }}
    QScrollBar:vertical {{ background: {BG}; width: 11px; }}
    QScrollBar::handle:vertical {{ background: {EDGE}; border-radius: 4px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: {LAV}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QStatusBar, QMenu, QToolTip {{ background: {BG2}; color: {FG}; }}
    QMenu::item:selected {{ background: {SELECTED}; }}
    QToolTip {{ border: 1px solid {LAV}; padding: 4px; }}
    QCheckBox::indicator {{ width: 14px; height: 14px; border: 2px solid {EDGE}; border-radius: 4px; }}
    QCheckBox::indicator:checked {{ background: {accent}; border: 4px solid {BG3}; width: 10px; height: 10px; }}
    QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {LAV}; }}
    """
