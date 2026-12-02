"""
oneclick.iso_manager - Stage 2: download and verify official ISO files.

It ONLY writes normal files into a normal folder (default <home>/OneClickOS/isos).
It never touches disks or partitions.

From the terminal:
    python -m oneclick.iso_manager list
    python -m oneclick.iso_manager download ubuntu

From Python (and later from the GUI):
    from oneclick.iso_manager import IsoManager
    result = IsoManager(progress=print).get_iso("ubuntu")
"""

from .catalog import Catalog, DistroEntry, load_catalog
from .checksums import sha256_file
from .errors import (CatalogError, ChecksumMismatch, DiskSpaceError, DownloadCancelled,
                     IsoManagerError, NetworkError, NotFoundError, SignatureError,
                     UnsafeLocationError)
from .manager import IsoManager, IsoResult, default_cache_dir
from .progress import Progress, ProgressCallback
from .windows_iso import check_windows_iso, open_download_page

__all__ = [
    "IsoManager", "IsoResult", "default_cache_dir", "load_catalog", "Catalog", "DistroEntry",
    "Progress", "ProgressCallback", "sha256_file", "check_windows_iso", "open_download_page",
    "IsoManagerError", "CatalogError", "NetworkError", "NotFoundError", "DiskSpaceError",
    "DownloadCancelled", "UnsafeLocationError", "SignatureError", "ChecksumMismatch",
]
