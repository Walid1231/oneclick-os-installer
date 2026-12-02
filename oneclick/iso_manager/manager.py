"""
manager.py - The main entry point: "get me a verified Ubuntu ISO".

    manager = IsoManager(progress=my_callback)
    result = manager.get_iso("ubuntu")
    print(result.path)          # the verified ISO

What get_iso() does, in order:
  1. Download the official checksum list (small text file) from the distro.
  2. Check its GPG signature (if GnuPG is available) - BEFORE downloading
     gigabytes, so a tampered list stops everything early.
  3. Find the ISO's name and official SHA-256 in that list.
  4. If the ISO is already in the cache folder: re-check its SHA-256 and reuse it.
  5. Otherwise download it (with resume), then check its SHA-256.
  6. Match -> save a ".verified.json" note.  No match -> move the file to
     the quarantine folder and raise ChecksumMismatch ("do not use it").

Cache folder layout (default: <your home>/OneClickOS/isos):
    isos/ubuntu/ubuntu-26.04.1-desktop-amd64.iso
    isos/ubuntu/ubuntu-26.04.1-desktop-amd64.iso.verified.json
    isos/ubuntu/SHA256SUMS + SHA256SUMS.gpg         (copies, for your records)
    isos/quarantine/<bad file>.DO-NOT-USE
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import requests

from ..utils.units import human_size
from .catalog import Catalog, DistroEntry, load_catalog
from .checksums import (extract_clearsigned_body, find_in_folder_listing, find_iso,
                        parse_checksums, sha256_file)
from .downloader import (DEFAULT_TIMEOUT, check_safe_folder, download_file, fetch_bytes,
                         make_session)
from .errors import ChecksumMismatch, IsoManagerError, NetworkError, SignatureError
from .progress import ProgressCallback, info
from .signature import SignatureResult, verify_signature


def default_cache_dir() -> Path:
    """Where ISOs are stored. Override with the ONECLICK_ISO_DIR environment variable."""
    custom = os.environ.get("ONECLICK_ISO_DIR")
    return Path(custom) if custom else Path.home() / "OneClickOS" / "isos"


@dataclass
class IsoResult:
    distro_id: str
    path: Path                    # the verified ISO file
    sha256: str
    signature: SignatureResult    # was the checksum list's signature checked?
    from_cache: bool = False      # True = it was already downloaded
    offline: bool = False         # True = no internet; compared with the hash saved earlier


@dataclass
class CatalogCheck:
    """Result of check_entry(): is this catalog entry still correct online?"""
    distro_id: str
    iso_name: str
    iso_url: str
    size: Optional[int]
    resumable: bool
    signature: SignatureResult


class IsoManager:
    def __init__(self, cache_dir: Optional[Path] = None, catalog: Optional[Catalog] = None,
                 session: Optional[requests.Session] = None,
                 progress: Optional[ProgressCallback] = None, retries: int = 3,
                 timeout=DEFAULT_TIMEOUT, backoff: float = 2.0,
                 require_signature: bool = False) -> None:
        self.cache_dir = check_safe_folder(Path(cache_dir) if cache_dir else default_cache_dir())
        self.catalog = catalog or load_catalog()
        self.session = session or make_session()
        self.progress = progress
        self.retries = retries
        self.timeout = timeout
        self.backoff = backoff
        # True = refuse to continue if the signature could not be checked (no GnuPG etc.)
        self.require_signature = require_signature

    # ------------------------------------------------------------------ helpers
    def _fetch(self, url: str, cancel: Optional[threading.Event] = None) -> bytes:
        return fetch_bytes(url, self.session, retries=self.retries, timeout=self.timeout,
                           backoff=self.backoff, cancel=cancel)

    def _checksum_url(self, entry: DistroEntry, cancel) -> str:
        """Full address of the checksum list (Fedora: found in the folder listing)."""
        if entry.checksum_file:
            return urljoin(entry.base_url, entry.checksum_file)
        listing = self._fetch(entry.base_url, cancel).decode("utf-8", errors="replace")
        return urljoin(entry.base_url, find_in_folder_listing(listing, entry.checksum_file_pattern))

    def _verified_checksums(self, entry: DistroEntry, folder: Optional[Path], cancel
                            ) -> tuple[dict[str, str], str, SignatureResult]:
        """Download the checksum list, check its signature, return ({name: sha256}, url, result)."""
        info(self.progress, f"Fetching the official checksum list for {entry.name}...")
        url = self._checksum_url(entry, cancel)
        raw = self._fetch(url, cancel)
        if folder is not None:
            (folder / url.rsplit("/", 1)[-1]).write_bytes(raw)   # keep a copy for your records

        if entry.signature_type == "none":
            sig = SignatureResult("skipped", "This catalog entry has no signature to check.")
        else:
            info(self.progress, "Checking the GPG signature of the checksum list...")
            keys = []
            for key_url in entry.key_urls:
                try:
                    keys.append(self._fetch(key_url, cancel))
                except IsoManagerError:
                    pass    # try the other key sources; no key at all -> "skipped" below
            if entry.signature_type == "detached":
                sig_url = urljoin(url, entry.signature_file)
                sig_bytes = self._fetch(sig_url, cancel)
                if folder is not None:
                    (folder / entry.signature_file).write_bytes(sig_bytes)
                sig = verify_signature(sig_bytes, entry.fingerprints, keys, data=raw)
            else:   # clearsigned
                sig = verify_signature(raw, entry.fingerprints, keys)

        if sig.status == "invalid":
            raise SignatureError(
                f"STOP: the checksum list for {entry.name} failed the signature check "
                f"({sig.detail}). It may have been tampered with. Nothing was downloaded."
            )
        if sig.status == "skipped" and self.require_signature:
            raise SignatureError(f"Signature check required but not possible: {sig.detail}")
        if sig.status == "skipped":
            info(self.progress, f"Note: {sig.detail} Continuing with the SHA-256 check only.")

        text = raw.decode("utf-8", errors="replace")
        if sig.signed_text is not None:
            text = sig.signed_text                       # gpg's verified copy (clearsigned)
        elif entry.signature_type == "clearsigned":
            text = extract_clearsigned_body(text)        # only the signed part, never the rest
        return parse_checksums(text), url, sig

    def _record_path(self, iso: Path) -> Path:
        return iso.with_name(iso.name + ".verified.json")

    def _write_record(self, iso: Path, entry: DistroEntry, sha: str, url: str, sig: SignatureResult) -> None:
        self._record_path(iso).write_text(json.dumps({
            "distro": entry.id, "name": entry.name, "version": entry.version,
            "file": iso.name, "sha256": sha, "source": url,
            "signature": sig.status, "signed_by": sig.fingerprint,
            "verified_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }, indent=2), encoding="utf-8")

    def quarantine(self, path: Path, reason: str) -> Path:
        """Move a bad file into the quarantine folder so it can never be used by accident."""
        qdir = self.cache_dir / "quarantine"
        qdir.mkdir(parents=True, exist_ok=True)
        target = qdir / f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}.DO-NOT-USE"
        os.replace(path, target)
        self._record_path(path).unlink(missing_ok=True)
        (qdir / "README.txt").write_text(
            "Files in this folder FAILED the checksum check.\n"
            "They are damaged or were tampered with. Do NOT use them.\n"
            "You can safely delete this whole folder.\n", encoding="utf-8")
        with open(qdir / "quarantine.log", "a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {target.name}  {reason}\n")
        return target

    # ------------------------------------------------------------------ main API
    def get_iso(self, distro_id: str, cancel: Optional[threading.Event] = None) -> IsoResult:
        """Return a verified ISO for `distro_id`, downloading it only if needed."""
        entry = self.catalog.get(distro_id)
        folder = check_safe_folder(self.cache_dir / entry.id)
        folder.mkdir(parents=True, exist_ok=True)

        try:
            checksums, checksum_url, sig = self._verified_checksums(entry, folder, cancel)
        except NetworkError:
            offline = self._offline_recheck(entry, folder, cancel)
            if offline is not None:
                return offline
            raise

        name, expected = find_iso(checksums, entry.iso_pattern)
        iso_url = urljoin(checksum_url, name)
        dest = folder / name

        # Already downloaded? Re-check it instead of downloading again.
        if dest.exists():
            info(self.progress, f"{name} is already downloaded. Re-checking its SHA-256...")
            actual = sha256_file(dest, self.progress, cancel)
            if actual == expected:
                self._write_record(dest, entry, actual, iso_url, sig)
                return IsoResult(entry.id, dest, actual, sig, from_cache=True)
            moved = self.quarantine(dest, "cached copy no longer matches the official SHA-256")
            info(self.progress, f"The saved copy was damaged and moved to {moved}. Downloading again.")

        info(self.progress, f"Downloading {name} from {iso_url}")
        download_file(iso_url, dest, session=self.session, progress=self.progress, cancel=cancel,
                      retries=self.retries, timeout=self.timeout, backoff=self.backoff)

        info(self.progress, "Download finished. Checking SHA-256 (this takes a minute for big files)...")
        actual = sha256_file(dest, self.progress, cancel)
        if actual != expected:
            moved = self.quarantine(dest, f"expected {expected}, got {actual}")
            raise ChecksumMismatch(
                "DO NOT USE THIS FILE. The download does not match the official SHA-256, so it is "
                "damaged or was changed by someone.\n"
                f"  expected: {expected}\n  got:      {actual}\n"
                f"It was moved to the quarantine folder: {moved}\n"
                "Run the download again. If it keeps failing, try again later or from another network.",
                quarantine_path=moved,
            )
        self._write_record(dest, entry, actual, iso_url, sig)
        return IsoResult(entry.id, dest, actual, sig)

    def _offline_recheck(self, entry: DistroEntry, folder: Path, cancel) -> Optional[IsoResult]:
        """No internet: if we verified this ISO before, compare it with the hash saved back then."""
        records = sorted(folder.glob("*.verified.json"))
        if not records:
            return None
        record = json.loads(records[-1].read_text(encoding="utf-8"))
        iso = folder / record["file"]
        if not iso.exists():
            return None
        info(self.progress, "No internet. Re-checking the saved ISO against the SHA-256 recorded "
                            "when it was first verified...")
        actual = sha256_file(iso, self.progress, cancel)
        if actual != record["sha256"]:
            moved = self.quarantine(iso, "changed since it was verified (offline check)")
            raise ChecksumMismatch(f"DO NOT USE: the saved ISO changed since it was verified. "
                                   f"Moved to {moved}.", quarantine_path=moved)
        sig = SignatureResult(record.get("signature", "skipped"),
                              "Checked when it was first downloaded.", record.get("signed_by"))
        return IsoResult(entry.id, iso, actual, sig, from_cache=True, offline=True)

    def list_cached(self) -> list[dict]:
        """Every verified ISO in the cache folder (from the .verified.json notes)."""
        found = []
        for record_file in sorted(self.cache_dir.glob("*/*.verified.json")):
            record = json.loads(record_file.read_text(encoding="utf-8"))
            iso = record_file.with_name(record["file"])
            record["path"] = str(iso)
            record["size"] = human_size(iso.stat().st_size) if iso.exists() else "missing"
            found.append(record)
        return found

    def check_entry(self, distro_id: str) -> CatalogCheck:
        """
        Is this catalog entry still correct? Downloads only the small files
        (checksum list, signature, key) and asks the server for the first
        byte of the ISO - never the whole ISO.
        """
        entry = self.catalog.get(distro_id)
        checksums, checksum_url, sig = self._verified_checksums(entry, None, None)
        name, _sha = find_iso(checksums, entry.iso_pattern)
        iso_url = urljoin(checksum_url, name)
        with self.session.get(iso_url, headers={"Range": "bytes=0-0"}, stream=True,
                              timeout=self.timeout) as r:
            if r.status_code >= 400:
                raise IsoManagerError(f"ISO not reachable: HTTP {r.status_code} for {iso_url}")
            resumable = r.status_code == 206
            size = None
            if resumable and "/" in r.headers.get("Content-Range", ""):
                size = int(r.headers["Content-Range"].rsplit("/", 1)[1])
            elif r.headers.get("Content-Length", "").isdigit():
                size = int(r.headers["Content-Length"])
        return CatalogCheck(entry.id, name, iso_url, size, resumable, sig)
