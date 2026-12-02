"""
main_window.py - The app's main window.

Left side: the list of steps (like a setup wizard).
Right side: the screen for the selected step.

Only step 1 works in this version. The other steps are shown greyed out
with the stage that will build them, so you can see where the app is going.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from .. import __version__
from .detect_page import DetectPage

# (title, works now?, note shown when it does not work yet)
STEPS = [
    ("1. Scan this PC", True, ""),
    ("2. Download ISO", False, "coming in Stage 2"),
    ("3. Installation settings", False, "coming in Stage 3"),
    ("4. Create USB", False, "coming in Stage 5"),
    ("5. Dual boot plan", False, "coming in Stage 6"),
]


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"OneClick OS Installer {__version__}")
        self.resize(1150, 760)

        central = QWidget()
        layout = QHBoxLayout(central)

        # --- Step list on the left ---
        self.steps = QListWidget()
        self.steps.setFixedWidth(230)
        for title, works, note in STEPS:
            item = QListWidgetItem(title if works else f"{title}\n    ({note})")
            if not works:
                item.setFlags(Qt.ItemFlag.NoItemFlags)   # greyed out, cannot be clicked
            self.steps.addItem(item)
        self.steps.setCurrentRow(0)

        # --- Screens on the right (one per working step) ---
        self.pages = QStackedWidget()
        self.detect_page = DetectPage()
        self.pages.addWidget(self.detect_page)
        self.steps.currentRowChanged.connect(self.pages.setCurrentIndex)

        layout.addWidget(self.steps)
        layout.addWidget(self.pages, 1)   # the "1" lets the screen take all spare width
        self.setCentralWidget(central)

        self.statusBar().showMessage("Read-only version: no disk can be changed.")
