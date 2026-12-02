"""
downloader.py - Download files safely, with resume, retries and progress.

How RESUME works (the important trick):
  1. We never write straight to "ubuntu.iso". We write to "ubuntu.iso.part".
  2. If the internet drops, the .part file stays on disk.
  3. Next time, we tell the server: "Range: bytes=1500000000-", which means
     "send me only the part I don't have yet, starting at byte 1.5 GB".
  4. A server that supports this answers "206 Partial Content" and we
     append to the .part file. A server that ignores it answers "200 OK"
     with the whole file, so we start over (correct, just slower).
  5. Only when every byte has arrived is .part renamed to the real name.

This module writes ONLY normal files inside a normal folder. It refuses
drive roots, system folders and raw devices (check_safe_folder).
"""

from __future__ import annotations

import errno       # error numbers, e.g. errno.ENOSPC = "No space left on device"
import json
import os
import shutil      # shutil.disk_usage() = how much free space a folder's drive has
import threading   # threading.Event is the "Cancel" button signal
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests    # the HTTP library (pip install requests)

from .. import __version__
from ..utils.units import human_size
from .errors import (DiskSpaceError, DownloadCancelled, IsoManagerError, NetworkError,
                     NotFoundError, UnsafeLocationError)
from .progress import ProgressCallback, ProgressTracker, info

# Tell servers who we are (polite, and helps them if something goes wrong).
USER_AGENT = f"OneClickOSInstaller/{__version__} (+https://github.com/Walid1231/oneclick-os-installer)"
# (connect timeout, read timeout) in seconds. Read timeout = max silence between two pieces of data.
DEFAULT_TIMEOUT = (15, 60)
CHUNK_SIZE = 1024 * 1024                 # write to disk 1 MiB at a time
FREE_SPACE_MARGIN = 512 * 1024 * 1024    # always leave at least 512 MiB free on the drive

# Errors that mean "the network had a hiccup; trying again may work".
RETRYABLE = (
    requests.ConnectionError,               # no internet, DNS failure, connection reset
    requests.Timeout,                       # server too slow
    requests.exceptions.ChunkedEncodingError,  # connection dropped in the middle of the file
)


class _ShortRead(Exception):
    """The server closed the connection before sending every byte."""


# ===========================================================================
# Safety checks
# ===========================================================================

# Folders we never write into (system folders on Linux and Windows).
_FORBIDDEN = [Path(p) for p in (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/sbin", "/sys", "/usr",
    "/var/lib",
)]
if os.name == "nt":
    _windir = os.environ.get("SystemRoot", r"C:\Windows")
    _FORBIDDEN += [Path(_windir), Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
                   Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))]


def check_safe_folder(folder: Path) -> Path:
    """
    Make sure `folder` is an ordinary folder. Returns the full (absolute) path.
    Raises UnsafeLocationError for raw devices, drive roots and system folders.
    """
    text = str(folder)
    # Raw devices: /dev/sda on Linux, \\.\PhysicalDrive0 on Windows. Writing there = disk wiped.
    if text.startswith(("/dev/", "\\\\.\\", "\\\\?\\", "//./")):
        raise UnsafeLocationError(f"'{text}' is a device, not a folder. ISOs go into normal folders only.")
    full = Path(folder).expanduser().resolve()
    if full.parent == full:   # "/" or "C:\" -> the parent of a root is itself
        raise UnsafeLocationError(f"'{full}' is the root of a drive. Please pick a normal folder.")
    for bad in _FORBIDDEN:
        try:
            bad_full = bad.resolve()
        except OSError:
            continue
        if full == bad_full or bad_full in full.parents:
            raise UnsafeLocationError(f"'{full}' is a system folder. Please pick a normal folder.")
    return full


def check_url(url: str) -> None:
    """Only HTTPS is allowed (encrypted, server identity checked). Plain HTTP only for local tests."""
    parsed = urlparse(url)
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        return
    raise IsoManagerError(f"Refusing a non-HTTPS address: {url}")


def check_free_space(folder: Path, needed_bytes: Optional[int]) -> None:
    """Raise DiskSpaceError if the drive holding `folder` cannot fit needed_bytes + a safety margin."""
    if needed_bytes is None:
        return  # size unknown: we will still catch "disk full" while writing
    free = shutil.disk_usage(folder).free
    if free < needed_bytes + FREE_SPACE_MARGIN:
        raise DiskSpaceError(
            f"Not enough free space in {folder}: need {human_size(needed_bytes)} "
            f"(+{human_size(FREE_SPACE_MARGIN)} spare), but only {human_size(free)} is free. "
            "Free up space or choose another folder."
        )


# ===========================================================================
# HTTP helpers
# ===========================================================================

def make_session() -> requests.Session:
    """A Session re-uses connections and sends our headers on every request."""
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    # "identity" = please do not compress. Compression would break byte counting and resume.
    session.headers["Accept-Encoding"] = "identity"
    return session


def _raise_for_status(response: requests.Response, url: str) -> None:
    """Turn HTTP error codes into clear, beginner-friendly errors."""
    if response.status_code in (404, 410):
        raise NotFoundError(
            f"The server says this file does not exist (HTTP {response.status_code}):\n  {url}\n"
            "Download links change when a distro publishes a new version. "
            "Update oneclick/iso_manager/catalog.json (or update the app)."
        )
    if response.status_code >= 400:
        raise IsoManagerError(f"The server answered HTTP {response.status_code} for {url}")


def _wait(seconds: float, cancel: Optional[threading.Event]) -> None:
    """Sleep, but wake up immediately if the user cancels."""
    if cancel is not None:
        if cancel.wait(seconds):
            raise DownloadCancelled("Cancelled by the user.")
    else:
        time.sleep(seconds)


def _network_error(url: str, attempts: int, exc: Exception) -> NetworkError:
    host = urlparse(url).hostname
    return NetworkError(
        f"Could not download from {host} after {attempts} tries ({type(exc).__name__}). "
        "Check your internet connection and try again. "
        "Anything already downloaded is kept, and the next try continues from there."
    )


def fetch_bytes(url: str, session: requests.Session, *, retries: int = 3,
                timeout=DEFAULT_TIMEOUT, backoff: float = 2.0,
                max_bytes: int = 20 * 1024 * 1024,
                cancel: Optional[threading.Event] = None) -> bytes:
    """Download a SMALL file (checksum list, signature, key) into memory, with retries."""
    check_url(url)
    for attempt in range(1, retries + 2):   # 1 first try + `retries` extra tries
        try:
            with session.get(url, timeout=timeout, stream=True) as r:
                _raise_for_status(r, url)
                data = bytearray()
                for chunk in r.iter_content(chunk_size=65536):
                    data += chunk
                    if len(data) > max_bytes:   # a checksum list is a few KB, never megabytes
                        raise IsoManagerError(f"{url} is unexpectedly large; refusing it.")
                return bytes(data)
        except RETRYABLE as exc:
            if attempt > retries:
                raise _network_error(url, attempt, exc) from exc
            _wait(backoff * 2 ** (attempt - 1), cancel)
    raise AssertionError("unreachable")


# ===========================================================================
# The big one: download a file with resume
# ===========================================================================

def _write(f, chunk: bytes) -> None:
    """Write one chunk. A separate function so the tests can simulate a full disk."""
    f.write(chunk)


def download_file(url: str, dest: Path, *, session: Optional[requests.Session] = None,
                  progress: Optional[ProgressCallback] = None,
                  cancel: Optional[threading.Event] = None,
                  retries: int = 3, timeout=DEFAULT_TIMEOUT, backoff: float = 2.0) -> Path:
    """
    Download `url` to the file `dest`, resuming a previous partial download if there is one.

    progress - function called with Progress updates (percent, speed, ETA)
    cancel   - a threading.Event; call cancel.set() (e.g. from a Cancel button) to stop.
               The partial file is kept so the next call resumes.
    retries  - how many times to retry after a network problem (each retry resumes)
    """
    check_url(url)
    session = session or make_session()
    dest = Path(dest)
    check_safe_folder(dest.parent)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")          # the file being downloaded
    meta_path = dest.with_name(dest.name + ".part.json")  # notes that make resuming safe

    attempt = 0
    while True:
        attempt += 1
        try:
            _download_once(url, part, meta_path, session, progress, cancel, timeout)
            break                                       # finished!
        except (*RETRYABLE, _ShortRead) as exc:
            if attempt > retries:
                raise _network_error(url, attempt, exc) from exc
            wait = backoff * 2 ** (attempt - 1)         # 2 s, 4 s, 8 s ... ("exponential backoff")
            info(progress, f"Connection problem ({type(exc).__name__}). "
                           f"Retrying in {wait:.0f}s (try {attempt + 1} of {retries + 1}), resuming...")
            _wait(wait, cancel)

    os.replace(part, dest)          # all bytes are there: give the file its real name
    meta_path.unlink(missing_ok=True)
    return dest


def _load_meta(meta_path: Path, url: str) -> dict:
    """Read the resume notes, but only if they belong to the same download URL."""
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return meta if meta.get("url") == url else {}
    except (OSError, ValueError):
        return {}


def _download_once(url: str, part: Path, meta_path: Path, session: requests.Session,
                   progress: Optional[ProgressCallback], cancel: Optional[threading.Event],
                   timeout) -> None:
    """One attempt: start (or continue) the download and write until done or an error."""
    meta = _load_meta(meta_path, url)
    have = part.stat().st_size if part.exists() else 0
    if have and not meta:
        have = 0                    # a .part file without notes: we can't trust it, start over

    # Resume from the same server we used before (download.fedoraproject.org sends
    # every visitor to a different mirror; mixing mirrors mid-file would be wrong).
    request_url = meta.get("final_url", url) if have else url
    headers = {}
    if have:
        headers["Range"] = f"bytes={have}-"            # "send me from byte `have` onwards"
        validator = meta.get("etag") or meta.get("last_modified")
        if validator:
            # "...but only if the file has not changed; otherwise send the whole new file"
            headers["If-Range"] = validator

    with session.get(request_url, headers=headers, stream=True, timeout=timeout) as r:
        if r.status_code == 416 and have:
            # "Range not satisfiable": we asked to start AFTER the end of the file.
            total = _total_from_content_range(r.headers.get("Content-Range"))
            if total == have:
                return              # we already had every byte
            part.unlink(missing_ok=True)   # our partial file is longer than the real file: discard
            raise _ShortRead("partial file did not match the server's file; restarting")
        _raise_for_status(r, request_url)

        if r.status_code == 206:    # 206 Partial Content: the server is resuming for us
            mode = "ab"             # append to the existing .part file
            total = _total_from_content_range(r.headers.get("Content-Range"))
        else:                       # 200 OK: the whole file is coming (fresh start)
            if have:
                info(progress, "The server cannot resume this file; starting from the beginning.")
            have = 0
            mode = "wb"             # overwrite
            length = r.headers.get("Content-Length")
            total = int(length) if length and length.isdigit() else None

        # Save notes so a later attempt can resume safely.
        meta_path.write_text(json.dumps({
            "url": url,
            "final_url": r.url,                         # the mirror we actually ended up on
            "etag": r.headers.get("ETag"),
            "last_modified": r.headers.get("Last-Modified"),
            "total": total,
        }), encoding="utf-8")

        # Check the free space BEFORE writing gigabytes.
        check_free_space(part.parent, (total - have) if total else None)

        tracker = ProgressTracker(progress, "download", total, start_bytes=have)
        with open(part, mode) as f:
            for chunk in r.iter_content(chunk_size=CHUNK_SIZE):
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled(
                        f"Download cancelled. The partial file was kept ({human_size(have)}); "
                        "run the same download again to continue."
                    )
                if not chunk:
                    continue
                try:
                    _write(f, chunk)
                except OSError as exc:
                    if exc.errno == errno.ENOSPC:   # "No space left on device"
                        raise DiskSpaceError(
                            f"The disk became full while downloading into {part.parent}. "
                            "Free up space, then run the download again: it will continue "
                            "where it stopped."
                        ) from exc
                    raise
                have += len(chunk)
                tracker.update(have)
        tracker.update(have, force=True)

    if total is not None and have < total:
        raise _ShortRead(f"connection closed early ({have} of {total} bytes)")
    if total is not None and have > total:
        part.unlink(missing_ok=True)
        raise IsoManagerError("Received more data than the file size; the partial file was deleted.")


def _total_from_content_range(value: Optional[str]) -> Optional[int]:
    """'bytes 100-999/1000' -> 1000 ; 'bytes */1000' -> 1000."""
    if not value or "/" not in value:
        return None
    total = value.rsplit("/", 1)[1].strip()
    return int(total) if total.isdigit() else None
