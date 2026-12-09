"""Shared GUI building blocks: theme, table model, workers, artwork loader."""

from __future__ import annotations

import hashlib
import os
import traceback
from functools import cached_property
from typing import Any, Callable

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QObject, QRunnable, QSize, QSortFilterProxyModel,
                            Qt, QThreadPool, QTimer, Signal)
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPushButton, QTableView, QToolButton, QVBoxLayout, QWidget)

from ..core import App as Core
from ..db import Database

PINK, MINT, LAV, PEACH, SKY = "#f4a7c3", "#a8e6cf", "#c3b1e1", "#ffd3b6", "#a7c7f4"
BG, BG2, BG3, FG, MUTED = "#1b1b24", "#23232f", "#2c2c3b", "#e8e6f0", "#8a8aa0"


def stylesheet(accent: str = PINK) -> str:
    return f"""
    QWidget {{ background: {BG}; color: {FG}; font-size: 10.5pt; }}
    QMainWindow::separator {{ background: {BG3}; width: 1px; }}
    QListWidget#nav {{ background: {BG2}; border: none; padding: 6px; outline: none; }}
    QListWidget#nav::item {{ padding: 7px 10px; border-radius: 8px; margin: 1px 0; }}
    QListWidget#nav::item:selected {{ background: {BG3}; color: {accent}; }}
    QListWidget#nav::item:hover {{ background: #2a2a38; }}
    QTableView, QTreeWidget, QListView, QTextBrowser, QPlainTextEdit {{ background: {BG2}; border: 1px solid {BG3};
        border-radius: 8px; gridline-color: {BG3}; selection-background-color: #4a3a60; alternate-background-color: #20202b; }}
    QHeaderView::section {{ background: {BG3}; color: {MUTED}; border: none; padding: 4px 6px; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {BG2}; border: 1px solid {BG3}; border-radius: 6px;
        padding: 4px 8px; }}
    QLineEdit:focus, QComboBox:focus {{ border-color: {accent}; }}
    QPushButton, QToolButton {{ background: {BG3}; border: 1px solid #3a3a4c; border-radius: 7px; padding: 5px 12px; }}
    QPushButton:hover, QToolButton:hover {{ border-color: {accent}; }}
    QPushButton#primary {{ background: {accent}; color: #1b1b24; font-weight: bold; border: none; }}
    QPushButton#danger {{ background: #e57373; color: #1b1b24; font-weight: bold; border: none; }}
    QLabel#h1 {{ font-size: 17pt; font-weight: bold; color: {accent}; }}
    QLabel#muted {{ color: {MUTED}; }}
    QLabel#card {{ background: {BG2}; border: 1px solid {BG3}; border-radius: 10px; padding: 12px; }}
    QProgressBar {{ background: {BG2}; border: 1px solid {BG3}; border-radius: 6px; text-align: center; }}
    QProgressBar::chunk {{ background: {accent}; border-radius: 6px; }}
    QTabBar::tab {{ background: {BG2}; padding: 6px 14px; border-top-left-radius: 8px; border-top-right-radius: 8px; }}
    QTabBar::tab:selected {{ background: {BG3}; color: {accent}; }}
    QSplitter::handle {{ background: {BG3}; }}
    QScrollBar:vertical {{ background: {BG}; width: 10px; }} QScrollBar::handle:vertical {{ background: #3a3a4c; border-radius: 5px; min-height: 30px; }}
    QStatusBar {{ background: {BG2}; color: {MUTED}; }}
    QMenu {{ background: {BG2}; border: 1px solid {BG3}; }} QMenu::item:selected {{ background: {BG3}; }}
    QCheckBox::indicator:checked {{ background: {accent}; border-radius: 3px; }}
    """


def pop_label(pct) -> str:
    """popularity_percentile (1 = most popular) -> readable label."""
    if pct is None:
        return "unknown"
    rest = round((1 - pct) * 100)
    return f"top {max(1, rest)}% most popular" if pct >= 0.5 else f"more obscure than {rest}% of the catalog"


def human(n) -> str:
    n = float(n or 0)
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PiB"


# ---------------------------------------------------------------------------
# Workers (each opens its own DB connection)
# ---------------------------------------------------------------------------

class _Signals(QObject):
    done = Signal(object)
    error = Signal(str)
    progress = Signal(int, int, str)


class _WorkerCore(Core):
    def __init__(self, paths, db_path):
        super().__init__(paths=paths)
        self.db_path = db_path

    @cached_property
    def db(self) -> Database:
        # Crash recovery belongs to app startup. A worker may be opening a
        # connection while a different worker is still applying a live plan.
        return Database(self.db_path)


class Worker(QRunnable):
    """Run ``fn(core, progress)`` in the thread pool with a private Core/DB."""

    def __init__(self, paths, db_path, fn: Callable, signals: _Signals):
        super().__init__()
        self.paths, self.db_path, self.fn = paths, db_path, fn
        self.signals = signals

    def run(self) -> None:
        core = _WorkerCore(self.paths, self.db_path)
        try:
            try:
                res = self.fn(core, lambda i, n, msg="": self.signals.progress.emit(int(i), int(n or 0), str(msg)))
            finally:
                db = core.__dict__.get("db")
                if db is not None:
                    db.close()
        except Exception as e:  # noqa: BLE001 - surfaced to the UI
            traceback.print_exc()
            self.signals.error.emit(f"{type(e).__name__}: {e}")
        else:
            self.signals.done.emit(res)


def run_bg(widget: QWidget, fn, on_done=None, on_progress=None, *, on_error=None) -> Worker:
    def error(msg):
        if on_error:
            on_error(msg)
        QMessageBox.warning(widget, "AnimeHound", msg)

    core = widget.window().core
    db = core.__dict__.get("db")
    # Keep the signal sender alive until the GUI has received queued callbacks,
    # even if the thread pool has already deleted the completed runnable.
    signals = _Signals(widget)
    if on_done:
        signals.done.connect(on_done, Qt.QueuedConnection)
    if on_progress:
        signals.progress.connect(on_progress, Qt.QueuedConnection)
    signals.error.connect(error, Qt.QueuedConnection)
    signals.done.connect(signals.deleteLater, Qt.QueuedConnection)
    signals.error.connect(signals.deleteLater, Qt.QueuedConnection)
    w = Worker(core.paths, db.path if db is not None else core.paths.db_file, fn, signals)
    QThreadPool.globalInstance().start(w)
    return w


# ---------------------------------------------------------------------------
# Generic dict table model
# ---------------------------------------------------------------------------

class DictTableModel(QAbstractTableModel):
    """Columns: list of (key, header, formatter|None)."""

    def __init__(self, columns: list[tuple], parent=None):
        super().__init__(parent)
        self.columns = columns
        self.rows: list[dict] = []
        self.icon_fn: Callable[[dict], QIcon | None] | None = None
        self.color_fn: Callable[[dict, str], str | None] | None = None
        self.checked: set = set()

    def set_rows(self, rows: list[dict]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.columns[section][1]
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        key, _h, fmt = (self.columns[index.column()] + (None,))[:3]
        v = row.get(key)
        if role == Qt.DisplayRole:
            if fmt:
                return fmt(v, row)
            if v is None:
                return ""
            if isinstance(v, float):
                return f"{v:g}"
            return str(v)
        if role == Qt.UserRole:  # sort key
            return v if v is not None else ""
        if role == Qt.DecorationRole and index.column() == 0 and self.icon_fn:
            return self.icon_fn(row)
        if role == Qt.ForegroundRole and self.color_fn:
            c = self.color_fn(row, key)
            return QColor(c) if c else None
        if role == Qt.ToolTipRole:
            return str(v) if v is not None else None
        return None

    def row_at(self, i: int) -> dict:
        return self.rows[i]


class SortProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSortRole(Qt.UserRole)
        self.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.setFilterKeyColumn(-1)

    def lessThan(self, a, b):
        x, y = a.data(Qt.UserRole), b.data(Qt.UserRole)
        try:
            return x < y
        except TypeError:
            return str(x) < str(y)


class TableView(QTableView):
    def __init__(self, model: DictTableModel, parent=None):
        super().__init__(parent)
        self.src = model
        self.proxy = SortProxy(self)
        self.proxy.setSourceModel(model)
        self.setModel(self.proxy)
        self.setSortingEnabled(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(26)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.setWordWrap(False)
        self.setContextMenuPolicy(Qt.CustomContextMenu)

    def selected_rows(self) -> list[dict]:
        rows = sorted({self.proxy.mapToSource(i).row() for i in self.selectionModel().selectedRows()})
        return [self.src.row_at(r) for r in rows]

    def current_row(self) -> dict | None:
        i = self.currentIndex()
        if not i.isValid():
            return None
        return self.src.row_at(self.proxy.mapToSource(i).row())

    def autosize(self, max_width: int = 420) -> None:
        self.resizeColumnsToContents()
        for c in range(self.src.columnCount()):
            if self.columnWidth(c) > max_width:
                self.setColumnWidth(c, max_width)


def add_shortcut(widget: QWidget, key: str, fn: Callable, text: str = "") -> QAction:
    a = QAction(text or key, widget)
    a.setShortcut(QKeySequence(key))
    a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
    a.triggered.connect(fn)
    widget.addAction(a)
    return a


def header(title: str, subtitle: str = "") -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 4)
    h = QLabel(title)
    h.setObjectName("h1")
    lay.addWidget(h)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("muted")
        s.setWordWrap(True)
        lay.addWidget(s)
    return w


def button(text: str, fn: Callable, primary: bool = False, danger: bool = False, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    if primary:
        b.setObjectName("primary")
    if danger:
        b.setObjectName("danger")
    if tip:
        b.setToolTip(tip)
    b.clicked.connect(lambda: fn())
    return b


def confirm(parent, title: str, text: str) -> bool:
    return QMessageBox.question(parent, title, text, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes


# ---------------------------------------------------------------------------
# Lazy artwork loader (disk cache; only requested for visible rows)
# ---------------------------------------------------------------------------

class _ArtSignals(QObject):
    loaded = Signal(str)


class _ArtJob(QRunnable):
    def __init__(self, cache_dir, url: str, sig: _ArtSignals):
        super().__init__()
        self.cache_dir, self.url, self.sig = cache_dir, url, sig

    def run(self) -> None:
        from ..library.artwork import cached_cover
        try:
            if cached_cover(self.cache_dir, self.url, fetch=True):
                self.sig.loaded.emit(self.url)
        except Exception:
            pass


class Artwork(QObject):
    """Lazy cover loader: Qt asks only for visible rows; downloads go through the
    hardened shared cache (library/artwork.py) on a small thread pool."""
    updated = Signal()

    def __init__(self, cache_dir, enabled: bool = True):
        super().__init__()
        self.dir = str(cache_dir)
        os.makedirs(self.dir, exist_ok=True)
        self.enabled = enabled
        self.mem: dict[str, QPixmap] = {}
        self.pending: set[str] = set()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(2)
        self.sig = _ArtSignals()
        self.sig.loaded.connect(self._loaded)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.updated.emit)

    def get(self, url: str | None, size: QSize) -> QPixmap | None:
        if not url:
            return None
        key = f"{url}@{size.width()}"
        if key in self.mem:
            return self.mem[key]
        if url in self.pending:
            return None
        from ..library.artwork import cover_cache
        p = cover_cache(self.dir).cached_path(url)
        if p is not None:
            pm = QPixmap(str(p))
            if not pm.isNull():
                pm = pm.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                if len(self.mem) > 2000:
                    self.mem.clear()
                self.mem[key] = pm
                return pm
        if self.enabled and url.startswith("https://"):
            self.pending.add(url)
            self.pool.start(_ArtJob(self.dir, url, self.sig))
        return None

    def _loaded(self, url: str) -> None:
        self.pending.discard(url)
        self._timer.start()
