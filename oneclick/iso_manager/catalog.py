"""
catalog.py - Load catalog.json and turn each entry into a DistroEntry object.

The catalog is data, not code: when a distro changes its links, only the
JSON file needs editing. load_catalog() also checks the file for mistakes
(missing fields, non-HTTPS links, broken patterns) so errors show up early.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .errors import CatalogError

CATALOG_PATH = Path(__file__).with_name("catalog.json")   # catalog.json sits next to this file


@dataclass
class DistroEntry:
    id: str                                   # short name used on the command line: "ubuntu"
    name: str                                 # "Ubuntu Desktop"
    version: str                              # "26.04 LTS (Resolute Raccoon)"
    arch: str                                 # "x86_64"
    download_page: str                        # official page for humans
    base_url: str                             # folder with ISO + checksum list
    iso_pattern: str                          # regex for the ISO's file name
    signature_type: str                       # "detached", "clearsigned" or "none"
    checksum_file: Optional[str] = None       # fixed checksum file name, or...
    checksum_file_pattern: Optional[str] = None   # ...a regex to find it in the folder listing
    signature_file: Optional[str] = None      # detached signature file name
    fingerprints: list[str] = field(default_factory=list)
    key_urls: list[str] = field(default_factory=list)
    unattended: str = ""                      # which answer-file format (for Stage 3)


@dataclass
class WindowsEntry:
    id: str
    name: str
    download_page: str
    hash_info: str


@dataclass
class Catalog:
    linux: dict[str, DistroEntry]
    windows: dict[str, WindowsEntry]

    def get(self, distro_id: str) -> DistroEntry:
        try:
            return self.linux[distro_id.lower()]
        except KeyError:
            raise CatalogError(f"Unknown distro '{distro_id}'. Choose one of: "
                               + ", ".join(self.linux)) from None


def _check_https(url: str, where: str) -> None:
    if not url.startswith("https://") and not url.startswith("http://127.0.0.1"):
        raise CatalogError(f"{where}: links must start with https:// (got {url})")


def parse_catalog(data: dict) -> Catalog:
    """Check the raw JSON data and build a Catalog. Raises CatalogError on mistakes."""
    linux: dict[str, DistroEntry] = {}
    for distro_id, raw in data.get("linux", {}).items():
        where = f"catalog entry '{distro_id}'"
        try:
            sig = raw.get("signature", {"type": "none"})
            entry = DistroEntry(
                id=distro_id, name=raw["name"], version=raw["version"], arch=raw["arch"],
                download_page=raw["download_page"], base_url=raw["base_url"],
                iso_pattern=raw["iso_pattern"], signature_type=sig["type"],
                checksum_file=raw.get("checksum_file"),
                checksum_file_pattern=raw.get("checksum_file_pattern"),
                signature_file=sig.get("file"),
                fingerprints=[f.replace(" ", "").upper() for f in sig.get("fingerprints", [])],
                key_urls=sig.get("key_urls", []),
                unattended=raw.get("unattended", ""),
            )
        except KeyError as exc:
            raise CatalogError(f"{where}: missing field {exc}") from None

        if not entry.base_url.endswith("/"):
            raise CatalogError(f"{where}: base_url must end with '/'")
        if bool(entry.checksum_file) == bool(entry.checksum_file_pattern):
            raise CatalogError(f"{where}: give exactly one of checksum_file / checksum_file_pattern")
        if entry.signature_type not in ("detached", "clearsigned", "none"):
            raise CatalogError(f"{where}: unknown signature type '{entry.signature_type}'")
        if entry.signature_type == "detached" and not entry.signature_file:
            raise CatalogError(f"{where}: detached signatures need signature.file")
        if entry.signature_type != "none" and not entry.fingerprints:
            raise CatalogError(f"{where}: signed entries need at least one fingerprint")
        for fpr in entry.fingerprints:
            if not re.fullmatch(r"[0-9A-F]{40}", fpr):
                raise CatalogError(f"{where}: fingerprint must be 40 hex characters: {fpr}")
        for pattern in (entry.iso_pattern, entry.checksum_file_pattern):
            if pattern:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise CatalogError(f"{where}: broken pattern {pattern!r}: {exc}") from None
        for url in [entry.base_url, entry.download_page, *entry.key_urls]:
            _check_https(url, where)
        linux[distro_id.lower()] = entry

    windows = {
        wid: WindowsEntry(wid, raw["name"], raw["download_page"], raw.get("hash_info", ""))
        for wid, raw in data.get("windows", {}).items()
    }
    return Catalog(linux, windows)


def load_catalog(path: Optional[Path] = None) -> Catalog:
    """Read catalog.json (or another file) and check it."""
    path = Path(path) if path else CATALOG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CatalogError(f"Cannot read the catalog {path}: {exc}") from exc
    return parse_catalog(data)
