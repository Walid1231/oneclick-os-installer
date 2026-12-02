"""
checksums.py - SHA-256 hashing and reading official checksum lists.

A checksum list is a small text file published next to the ISOs. Each line
says "this file should have this SHA-256". Distros use different formats:

  Ubuntu / Debian:  5f2b...e1  ubuntu-26.04.1-desktop-amd64.iso
  Linux Mint:       5f2b...e1 *linuxmint-22.3-cinnamon-64bit.iso   ("*" = binary mode)
  Fedora:           SHA256 (Fedora-Workstation-Live-45-1.6.x86_64.iso) = 5f2b...e1
"""

from __future__ import annotations

import hashlib     # Python's built-in hashing (SHA-256 and others)
import re
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from .errors import CatalogError, DownloadCancelled
from .progress import ProgressCallback, ProgressTracker

HASH_CHUNK = 4 * 1024 * 1024   # read 4 MiB at a time: a 6 GB ISO never needs 6 GB of RAM

# Line formats (see the top of this file). (?P<name>...) gives a part of the match a name.
_GNU_LINE = re.compile(r"^(?P<hash>[0-9a-fA-F]{64})\s+\*?(?P<name>\S.*?)\s*$")
_BSD_LINE = re.compile(r"^SHA256\s*\((?P<name>.+)\)\s*=\s*(?P<hash>[0-9a-fA-F]{64})\s*$")


def sha256_file(path: Path, progress: Optional[ProgressCallback] = None,
                cancel: Optional[threading.Event] = None) -> str:
    """
    Compute the SHA-256 of a file and return it as 64 lowercase hex characters.
    The file is read in 4 MiB pieces and fed to the hasher piece by piece.
    """
    path = Path(path)
    total = path.stat().st_size
    hasher = hashlib.sha256()
    tracker = ProgressTracker(progress, "verify", total)
    done = 0
    with open(path, "rb") as f:                       # "rb" = read, binary
        while True:
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled("Checksum calculation cancelled.")
            chunk = f.read(HASH_CHUNK)
            if not chunk:                             # empty = end of file
                break
            hasher.update(chunk)                      # add this piece to the running hash
            done += len(chunk)
            tracker.update(done)
    tracker.update(done, force=True)
    return hasher.hexdigest()


def parse_checksums(text: str) -> dict[str, str]:
    """Read a checksum list into {file name: sha256}. Lines in other formats are ignored."""
    result: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        match = _BSD_LINE.match(line) or _GNU_LINE.match(line)
        if match:
            name = match.group("name").strip()
            if name.startswith("./"):
                name = name[2:]
            result[name] = match.group("hash").lower()
    return result


def extract_clearsigned_body(text: str) -> str:
    """
    A "clearsigned" file (Fedora) wraps the checksum lines like this:

        -----BEGIN PGP SIGNED MESSAGE-----
        Hash: SHA256

        <the signed lines>
        -----BEGIN PGP SIGNATURE-----
        ...
        -----END PGP SIGNATURE-----

    Only the lines between the header and the signature are protected by the
    signature. Anything an attacker adds OUTSIDE that block is not, so we
    must never read hashes from there. This function returns just the
    signed block. (When GnuPG is installed we use GnuPG's own output instead.)
    """
    lines = text.splitlines()
    begin = "-----BEGIN PGP SIGNED MESSAGE-----"
    sig = "-----BEGIN PGP SIGNATURE-----"
    if lines.count(begin) != 1 or lines.count(sig) != 1:
        raise CatalogError("The checksum file is not a single clearsigned message.")
    start = lines.index(begin) + 1
    while start < len(lines) and lines[start].strip():   # skip "Hash: SHA256" header lines
        start += 1
    end = lines.index(sig)
    body = lines[start + 1:end]
    # Lines starting with "-" are "dash-escaped" as "- -..." in the signed text.
    return "\n".join(l[2:] if l.startswith("- ") else l for l in body)


def find_iso(checksums: dict[str, str], pattern: str) -> tuple[str, str]:
    """Find the one file whose name matches `pattern`. Returns (file name, sha256)."""
    regex = re.compile(pattern)
    matches = sorted(name for name in checksums if regex.fullmatch(name))
    if not matches:
        listed = ", ".join(sorted(checksums)) or "(none)"
        raise CatalogError(
            f"No file matching '{pattern}' is in the official checksum list. "
            "The distro probably released a new version: update catalog.json.\n"
            f"Files in the list: {listed}"
        )
    if len(matches) > 1:
        # Several versions are listed (e.g. Ubuntu keeps 26.04 AND 26.04.1). If the pattern
        # marks the version with (?P<version>...), pick the newest one.
        if "version" not in regex.groupindex:
            raise CatalogError(f"More than one file matches '{pattern}': {', '.join(matches)}. "
                               "Make the pattern in catalog.json more specific, or mark the "
                               "version part with (?P<version>...) so the newest is chosen.")

        def version_key(name: str) -> tuple[int, ...]:
            # "26.04.1" -> (26, 4, 1), which sorts after "26.04" -> (26, 4)
            return tuple(int(n) for n in re.findall(r"\d+", regex.fullmatch(name).group("version")))

        newest = max(matches, key=version_key)
        return newest, checksums[newest]
    return matches[0], checksums[matches[0]]


def find_in_folder_listing(html: str, pattern: str) -> str:
    """
    Find a file name in a web server's folder listing page (the plain
    "Index of /..." pages). Used for Fedora, whose checksum file name changes
    with every respin. If several match, the newest-sorting name wins.
    """
    regex = re.compile(pattern)
    names = {unquote(href.rsplit("/", 1)[-1]) for href in re.findall(r'href="([^"?#]+)"', html)}
    matches = sorted(n for n in names if regex.fullmatch(n))
    if not matches:
        raise CatalogError(f"No file matching '{pattern}' found in the folder listing. "
                           "Update catalog.json.")
    return matches[-1]
