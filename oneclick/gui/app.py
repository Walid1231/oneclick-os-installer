"""
app.py - Starts the program window.

    main()               -> opens the window and starts a scan
    main(["--selftest"]) -> builds the window, runs one scan, prints a line
                            and exits. GitHub uses this to check the app
                            works before it builds the .exe.

Log file (useful when something goes wrong):
    Windows: %LOCALAPPDATA%\\OneClickOSInstaller\\logs\\app.log
    Linux:   ~/.local/state/OneClickOSInstaller/logs/app.log
"""

from __future__ import annotations

import logging
import os
import sys
import traceback
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import QApplication, QMessageBox

from .main_window import MainWindow


def _log_file() -> Optional[Path]:
    """Where the log goes. Returns None if the folder cannot be created."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "state")
    folder = Path(base) / "OneClickOSInstaller" / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return folder / "app.log"
    except OSError:
        return None


def _setup_logging() -> None:
    """Send log messages to the log file (with the time on every line)."""
    path = _log_file()
    if path is None:
        return
    logging.basicConfig(
        filename=str(path),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        encoding="utf-8",
    )


def _show_crash(exc_type, exc, tb) -> None:
    """
    The .exe has no console window, so a crash would be invisible.
    This shows a message box instead, and writes the details to the log.
    """
    details = "".join(traceback.format_exception(exc_type, exc, tb))
    logging.getLogger("crash").error(details)
    QMessageBox.critical(None, "Unexpected error",
                         f"{exc_type.__name__}: {exc}\n\nDetails were saved to the log file.")


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    selftest = "--selftest" in argv

    _setup_logging()
    app = QApplication(argv)
    app.setApplicationName("OneClick OS Installer")
    app.setStyle("Fusion")          # same clean look on Windows and Linux
    sys.excepthook = _show_crash    # catch errors that nobody else catches

    window = MainWindow()

    if selftest:
        # Run one scan without the background thread and print a summary.
        from ..detector import detect_system
        info = detect_system()
        window.detect_page.on_done(info)
        rows = window.detect_page.disk_table.rowCount()
        print(f"selftest ok: {len(info.disks)} disk(s), {rows} row(s) shown, "
              f"boot mode {info.boot_mode}, warnings {len(info.warnings)}")
        return 0 if rows == len(info.disks) else 1

    window.show()
    window.detect_page.start_scan()   # scan straight away, no click needed
    return app.exec()                 # keep the window open until the user closes it
