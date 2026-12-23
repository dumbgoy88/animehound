"""Small, non-focusable sidebar companion."""

from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

ART = Path(__file__).resolve().parents[1] / "assets" / "megawan"
PAGES = {
    "RecommendPage": ("recommend", "Trust me on this OVA."),
    "DuplicatesPage": ("duplicate", "Wait. I'm seeing double."),
    "LibraryPage": ("idle", "I saved your place."),
    "ReviewPage": ("searching", "Time for a closer look."),
    "WatchlistPage": ("backlog", "Just one more episode?"),
    "OrganizePage": ("scanning", "Alphabetical by paw, please."),
    "DiscoveryPage": ("rare", "Let's find a hidden gem."),
}


def mascot_pixmap(size: int, pose="default") -> QPixmap:
    pixmap = QPixmap(str(ART / f"{pose}.png"))
    pixmap = pixmap.scaled(size * 2, size * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    pixmap.setDevicePixelRatio(2)
    return pixmap


class Companion(QWidget):
    def __init__(self, core):
        super().__init__()
        self.core = core
        self.setObjectName("companion")
        layout = QVBoxLayout(self)
        self.portrait = QLabel(objectName="portrait")
        self.portrait.setAlignment(Qt.AlignCenter)
        self.portrait.setToolTip("Megawan  ·  Archive club")
        self.speech = QLabel(objectName="speech")
        self.speech.setAlignment(Qt.AlignCenter)
        self.speech.setWordWrap(True)
        self.speech.setText("Megawan  ✦  Archive club")
        self.speech.setTextFormat(Qt.PlainText)
        layout.addWidget(self.portrait)
        layout.addWidget(self.speech)
        self.pose = "default"
        self.last_line = ""
        self.spoke = float("-inf")
        self.blink = QTimer(self, interval=9000)
        self.blink.timeout.connect(self._blink)
        self.restore = QTimer(self, singleShot=True)
        self.restore.timeout.connect(self._paint)
        self.configure()

    def configure(self):
        settings = self.core.settings
        self.setVisible(settings.show_mascot)
        self.speech.setVisible(settings.mascot_dialogue)
        self.restore.stop()
        self.blink.stop()
        if settings.show_mascot and not settings.reduced_motion:
            self.blink.start()
        self._paint()

    def visit(self, page):
        if self.isHidden():
            return
        self.pose, line = PAGES.get(page, ("default", "Welcome back to the stacks!"))
        self.restore.stop()
        self._paint()
        if self.core.settings.mascot_dialogue:
            if line != self.last_line and monotonic() - self.spoke >= 15:
                self.speech.setText(line)
                self.spoke = monotonic()
                self.last_line = line
            else:
                self.speech.setText("Megawan  ✦  Archive club")

    def _paint(self, pose=None):
        self.portrait.setPixmap(mascot_pixmap(96, pose or self.pose))

    def _blink(self):
        if self.isVisible() and self.pose == "default" and not self.restore.isActive():
            self._paint("blink")
            self.restore.start(180)

    def mousePressEvent(self, event):
        if not self.core.settings.reduced_motion and event.button() == Qt.LeftButton:
            self._paint("favorite")
            self.restore.start(1000)
        super().mousePressEvent(event)
