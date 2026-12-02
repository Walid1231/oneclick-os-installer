"""
detect_page.py - Step 1 of the app: "Scan this PC".

What the user sees:
  - a green banner saying this version cannot change any disk
  - a "Scan this PC" button (the scan also starts by itself when the app opens)
  - three tables: System, Disks, and Partitions of the selected disk
  - "Copy report" and "Save report..." buttons

The scan runs in a BACKGROUND THREAD. If it ran on the main thread, the
window would freeze ("Not responding") while PowerShell is working.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..detector import detect_system
from ..detector.models import SystemInfo
from ..detector.report import (
    DISK_HEADERS,
    PARTITION_HEADERS,
    SYSTEM_DISK_NOTE,
    SYSTEM_HEADERS,
    disk_rows,
    partition_rows,
    render_report,
    system_rows,
)

log = logging.getLogger(__name__)   # writes into the app's log file


class DetectWorker(QThread):
    """Runs detect_system() in the background and reports back with a signal."""

    # Signals are Qt's way to send a message from one thread to another safely.
    done = Signal(object)    # carries the SystemInfo when the scan works
    failed = Signal(str)     # carries an error message when it does not

    def run(self) -> None:
        # This method runs in the background thread.
        try:
            self.done.emit(detect_system())
        except Exception as exc:  # we want ANY error shown to the user, not a crash
            log.exception("Scan failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")


def _make_table(headers: list[str]) -> QTableWidget:
    """Create a read-only table with the given column titles."""
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)        # user cannot type in it
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)  # click selects a whole row
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.verticalHeader().setVisible(False)                                    # hide row numbers
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)        # columns fit their text
    header.setStretchLastSection(True)                                          # last column fills the rest
    return table


def _fill(table: QTableWidget, rows: list[list[str]]) -> None:
    """Put rows of text into a table, replacing what was there."""
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            table.setItem(r, c, QTableWidgetItem(text))


class DetectPage(QWidget):
    """The whole 'Scan this PC' screen."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.info: Optional[SystemInfo] = None        # last scan result
        self.worker: Optional[DetectWorker] = None    # the running background scan

        layout = QVBoxLayout(self)

        # --- Safety banner (draw.io-style green box) ---
        banner = QLabel(
            "Safe mode: this version only READS information about your PC. "
            "It cannot change, format or erase any disk."
        )
        banner.setWordWrap(True)
        banner.setStyleSheet(
            "background:#d5e8d4; border:1px solid #82b366; padding:8px; color:#1b3d12;"
        )
        layout.addWidget(banner)

        # --- Button row ---
        row = QHBoxLayout()
        self.scan_btn = QPushButton("Scan this PC")
        self.scan_btn.clicked.connect(self.start_scan)
        self.copy_btn = QPushButton("Copy report")
        self.copy_btn.clicked.connect(self.copy_report)
        self.save_btn = QPushButton("Save report...")
        self.save_btn.clicked.connect(self.save_report)
        self.copy_btn.setEnabled(False)   # nothing to copy until a scan finished
        self.save_btn.setEnabled(False)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)      # range 0..0 = moving "busy" bar
        self.progress.setMaximumWidth(160)
        self.progress.setVisible(False)
        self.status = QLabel("Press 'Scan this PC' to start.")
        for w in (self.scan_btn, self.copy_btn, self.save_btn, self.progress, self.status):
            row.addWidget(w)
        row.addStretch(1)
        layout.addLayout(row)

        # --- System table ---
        self.system_table = _make_table(SYSTEM_HEADERS)
        layout.addWidget(self._group("This computer", self.system_table), 3)

        # --- Disks table: clicking a disk shows its partitions ---
        self.disk_table = _make_table(DISK_HEADERS)
        self.disk_table.itemSelectionChanged.connect(self.show_partitions)
        layout.addWidget(self._group("Disks (click one to see its partitions)", self.disk_table), 2)

        # --- Partitions table ---
        self.part_table = _make_table(PARTITION_HEADERS)
        self.part_group = self._group("Partitions", self.part_table)
        layout.addWidget(self.part_group, 3)

        # --- Warnings (hidden until there are some) ---
        self.warn_label = QLabel()
        self.warn_label.setWordWrap(True)
        self.warn_label.setStyleSheet(
            "background:#fff2cc; border:1px solid #d6b656; padding:6px; color:#5c4a00;"
        )
        self.warn_label.setVisible(False)
        layout.addWidget(self.warn_label)

    @staticmethod
    def _group(title: str, widget: QWidget) -> QGroupBox:
        """Wrap a widget in a titled frame."""
        box = QGroupBox(title)
        inner = QVBoxLayout(box)
        inner.addWidget(widget)
        return box

    # ------------------------------------------------------------------ scan
    def start_scan(self) -> None:
        """Start a background scan (ignored if one is already running)."""
        if self.worker is not None and self.worker.isRunning():
            return
        self.scan_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.status.setText("Scanning... (reading only)")
        log.info("Scan started")
        self.worker = DetectWorker(self)
        self.worker.done.connect(self.on_done)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self._scan_finished)
        self.worker.start()

    def _scan_finished(self) -> None:
        """Runs when the background thread ends, success or not."""
        self.scan_btn.setEnabled(True)
        self.progress.setVisible(False)

    def on_failed(self, message: str) -> None:
        """Show a scan error in the status line and a message box."""
        self.status.setText("Scan failed. See the message.")
        QMessageBox.warning(self, "Scan failed", message)

    def on_done(self, info: SystemInfo) -> None:
        """Show the scan result in the three tables."""
        self.info = info
        log.info("Scan finished: %d disk(s), boot mode %s", len(info.disks), info.boot_mode)

        _fill(self.system_table, system_rows(info))
        rows = disk_rows(info)
        _fill(self.disk_table, rows)

        # Make the disk with the running OS bold so it stands out.
        for r, row in enumerate(rows):
            if SYSTEM_DISK_NOTE in row[-1]:
                for c in range(self.disk_table.columnCount()):
                    item = self.disk_table.item(r, c)
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)

        # Select the first disk so its partitions show straight away.
        if rows:
            self.disk_table.selectRow(0)
        else:
            self.part_table.setRowCount(0)

        # Warnings
        if info.warnings:
            self.warn_label.setText("Warnings:\n" + "\n".join(f"- {w}" for w in info.warnings))
            self.warn_label.setVisible(True)
        else:
            self.warn_label.setVisible(False)

        self.status.setText(f"Found {len(info.disks)} disk(s). Nothing was changed.")
        self.copy_btn.setEnabled(True)
        self.save_btn.setEnabled(True)

    def show_partitions(self) -> None:
        """Fill the partitions table for the disk selected in the disks table."""
        selected = self.disk_table.selectionModel().selectedRows()
        if not selected or self.info is None:
            self.part_table.setRowCount(0)
            return
        disk = self.info.disks[selected[0].row()]
        self.part_group.setTitle(f"Partitions on {disk.name} ({disk.partition_table})")
        _fill(self.part_table, partition_rows(disk))

    # ---------------------------------------------------------------- report
    def copy_report(self) -> None:
        """Copy the text report to the clipboard (handy for pasting into chat)."""
        if self.info is None:
            return
        QGuiApplication.clipboard().setText(render_report(self.info))
        self.status.setText("Report copied to the clipboard.")

    def save_report(self) -> None:
        """Save the report as a .txt (tables) or .json (data) file."""
        if self.info is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save report", "oneclick-report.txt",
            "Text report (*.txt);;JSON data (*.json)",
        )
        if not path:
            return  # user pressed Cancel
        try:
            with open(path, "w", encoding="utf-8") as f:
                if path.lower().endswith(".json"):
                    json.dump(self.info.to_dict(), f, indent=2)
                else:
                    f.write(render_report(self.info))
        except OSError as exc:
            QMessageBox.warning(self, "Could not save", str(exc))
            return
        self.status.setText(f"Saved: {path}")
