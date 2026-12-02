"""
oneclick.detector - Stage 1: the READ-ONLY system detector.

Use it from other code like this:

    from oneclick.detector import detect_system
    info = detect_system()          # a SystemInfo object
    print(info.boot_mode)           # "UEFI" or "Legacy BIOS"
"""

from __future__ import annotations

import platform

from .models import DiskInfo, PartitionInfo, SystemInfo
from .report import render_report


def detect_system() -> SystemInfo:
    """Pick the right detector for the OS we are running on, and run it."""
    current = platform.system()          # "Windows", "Linux" or "Darwin" (macOS)
    if current == "Windows":
        from .windows import detect_windows   # imported only when needed
        return detect_windows()
    if current == "Linux":
        from .linux import detect_linux
        return detect_linux()
    raise RuntimeError(f"Unsupported operating system: {current} (only Windows and Linux)")


__all__ = ["detect_system", "render_report", "SystemInfo", "DiskInfo", "PartitionInfo"]
