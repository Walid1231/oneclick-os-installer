"""
windows_iso.py - The Windows ISO special case.

Microsoft creates a personal download link for each visitor, valid for 24
hours. There is no permanent official link, so we do NOT try to automate or
copy Microsoft's website. Instead:

  1. open_download_page()  opens Microsoft's official page in the browser,
                           so the user downloads the ISO there, normally.
  2. check_windows_iso()   calculates the SHA-256 of the ISO the user chose
                           and compares it with the value the user copies
                           from Microsoft's "Verify your download" table.

Nothing here downloads anything or changes any file. It only READS the ISO.
"""

from __future__ import annotations

import re
import threading
import webbrowser   # opens a web page in the user's default browser
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .catalog import Catalog, load_catalog
from .checksums import sha256_file
from .progress import ProgressCallback

ISO_SECTOR = 2048          # CD/DVD images are made of 2048-byte "sectors"
DESCRIPTOR_SECTOR = 16     # sector 16 holds the "Primary Volume Descriptor" with the disc label


@dataclass
class WindowsIsoCheck:
    path: Path
    size: int
    sha256: str                       # what we calculated
    expected: Optional[str]           # what Microsoft published (pasted by the user)
    matches: Optional[bool]           # True / False, or None if nothing to compare with
    volume_label: Optional[str]       # disc name inside the ISO, e.g. "CCCOMA_X64FRE_EN-US_DV9"


def open_download_page(edition: str = "windows11", catalog: Optional[Catalog] = None) -> str:
    """Open Microsoft's official download page in the browser. Returns the address."""
    catalog = catalog or load_catalog()
    url = catalog.windows[edition].download_page
    webbrowser.open(url)
    return url


def normalize_hash(text: str) -> str:
    """
    Clean up a pasted hash: remove spaces/dashes, make lower case, check length.
    'AB12 CD34 ...' -> 'ab12cd34...'. Raises ValueError if it is not a SHA-256.
    """
    clean = re.sub(r"[\s:-]", "", text).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", clean):
        raise ValueError("That is not a SHA-256 value (it must be 64 characters of 0-9 and A-F).")
    return clean


def read_iso_label(path: Path) -> Optional[str]:
    """
    Read the disc label stored inside an ISO file (read-only).
    Every ISO 9660 image has "CD001" at a fixed place; the label follows it.
    Returns None if the file does not look like an ISO.
    """
    with open(path, "rb") as f:
        f.seek(DESCRIPTOR_SECTOR * ISO_SECTOR)
        sector = f.read(ISO_SECTOR)
    if len(sector) < 72 or sector[1:6] != b"CD001":
        return None
    return sector[40:72].decode("ascii", errors="replace").strip() or None


def check_windows_iso(path: Path, expected_sha256: Optional[str] = None,
                      progress: Optional[ProgressCallback] = None,
                      cancel: Optional[threading.Event] = None) -> WindowsIsoCheck:
    """Calculate the SHA-256 of a Windows ISO and compare it with Microsoft's value (if given)."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"No file at {path}")
    expected = normalize_hash(expected_sha256) if expected_sha256 else None
    actual = sha256_file(path, progress, cancel)
    return WindowsIsoCheck(
        path=path,
        size=path.stat().st_size,
        sha256=actual,
        expected=expected,
        matches=(actual == expected) if expected else None,
        volume_label=read_iso_label(path),
    )
