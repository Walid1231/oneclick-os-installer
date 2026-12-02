"""
errors.py - Every problem the ISO manager can report, as its own error type.

Having one error type per problem lets the CLI and the GUI react properly:
e.g. "no internet" -> suggest trying again; "checksum mismatch" -> big red
warning; "cancelled" -> no error at all, just stop quietly.

Every error message is written for a beginner: what happened + what to do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional


class IsoManagerError(Exception):
    """Base class: catch this to catch every ISO manager problem."""


class CatalogError(IsoManagerError):
    """catalog.json is wrong or out of date (e.g. the distro released a new version)."""


class NetworkError(IsoManagerError):
    """No internet, DNS failure, timeout... even after retrying."""


class NotFoundError(IsoManagerError):
    """The server answered 404: the file is not at that address any more."""


class DiskSpaceError(IsoManagerError):
    """Not enough free space in the download folder."""


class DownloadCancelled(IsoManagerError):
    """The user pressed Cancel (or Ctrl+C). The partial file is kept for resuming."""


class UnsafeLocationError(IsoManagerError):
    """The chosen folder is a drive root, a system folder or a raw device."""


class SignatureError(IsoManagerError):
    """The checksum list is not signed by the distro's official key."""


class ChecksumMismatch(IsoManagerError):
    """The downloaded file does not match the official SHA-256. DO NOT USE IT."""

    def __init__(self, message: str, quarantine_path: Optional[Path] = None) -> None:
        super().__init__(message)
        self.quarantine_path = quarantine_path   # where the bad file was moved to
