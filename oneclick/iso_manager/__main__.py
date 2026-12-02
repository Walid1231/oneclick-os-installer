"""
Command line for the ISO manager.

    python -m oneclick.iso_manager list                    supported distros
    python -m oneclick.iso_manager download ubuntu         download + verify (resumes automatically)
    python -m oneclick.iso_manager cached                  ISOs already downloaded and verified
    python -m oneclick.iso_manager check [ubuntu]          test catalog links (small files only)
    python -m oneclick.iso_manager windows open            open Microsoft's official download page
    python -m oneclick.iso_manager windows check FILE.iso  SHA-256 of a Windows ISO + compare

Options for download/check:  --dir FOLDER   --require-signature   --retries N

Exit codes: 0 = OK, 1 = error, 2 = checksum/signature FAILED, 130 = cancelled.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..utils.units import human_size
from .catalog import load_catalog
from .errors import ChecksumMismatch, DownloadCancelled, IsoManagerError, SignatureError
from .manager import IsoManager, default_cache_dir
from .progress import Progress, render_text_bar
from .windows_iso import check_windows_iso, normalize_hash, open_download_page


class TerminalProgress:
    """Draws progress on ONE line (\\r jumps back to the start of the line)."""

    def __init__(self) -> None:
        self.on_bar_line = False

    def __call__(self, p: Progress) -> None:
        if p.phase == "info":
            if self.on_bar_line:
                print()                       # finish the bar line before a message
                self.on_bar_line = False
            print(f"- {p.message}")
            return
        line = render_text_bar(p)
        print("\r" + line.ljust(110), end="", flush=True)
        self.on_bar_line = True
        if p.percent is not None and p.percent >= 100:
            print()
            self.on_bar_line = False


def _manager(args, progress=None) -> IsoManager:
    return IsoManager(cache_dir=Path(args.dir) if args.dir else None, progress=progress,
                      retries=args.retries, require_signature=args.require_signature)


def cmd_list(_args) -> int:
    catalog = load_catalog()
    print("Linux (downloaded and verified automatically):")
    for e in catalog.linux.values():
        print(f"  {e.id:<8} {e.name} {e.version}  [{e.arch}]  signature: {e.signature_type}")
        print(f"           {e.download_page}")
    print("Windows (you download it from Microsoft, the app verifies it):")
    for w in catalog.windows.values():
        print(f"  {w.id:<10} {w.name}\n             {w.download_page}")
    print(f"\nDownload folder: {default_cache_dir()}  (change with --dir or ONECLICK_ISO_DIR)")
    return 0


def cmd_download(args) -> int:
    progress = TerminalProgress()
    result = _manager(args, progress).get_iso(args.distro)
    print()
    print("VERIFIED - safe to use:" if not result.offline else "VERIFIED (offline re-check):")
    print(f"  file:      {result.path}")
    print(f"  size:      {human_size(result.path.stat().st_size)}")
    print(f"  SHA-256:   {result.sha256}")
    print(f"  signature: {result.signature.status} - {result.signature.detail}")
    if result.from_cache:
        print("  (was already downloaded; nothing was downloaded again)")
    return 0


def cmd_cached(args) -> int:
    records = _manager(args).list_cached()
    if not records:
        print("No verified ISOs yet.")
    for r in records:
        print(f"  {r['distro']:<8} {r['file']}  ({r['size']})  verified {r['verified_at']}, "
              f"signature {r['signature']}")
    return 0


def _github_annotation(level: str, title: str, message: str) -> None:
    """On GitHub Actions, also show the result as a note on the run's summary page."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        text = message.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        print(f"::{level} title=catalog {title}::{text}")


def cmd_check(args) -> int:
    manager = _manager(args, TerminalProgress())
    ids = [args.distro] if args.distro else list(manager.catalog.linux)
    failed = 0
    for distro_id in ids:
        try:
            c = manager.check_entry(distro_id)
            line = (f"OK   {distro_id:<8} {c.iso_name}  {human_size(c.size)}  "
                    f"resume={'yes' if c.resumable else 'NO'}  signature={c.signature.status}"
                    f" ({c.signature.fingerprint or c.signature.detail})")
            print(line)
            _github_annotation("notice", distro_id, line)
        except IsoManagerError as exc:
            failed += 1
            print(f"FAIL {distro_id:<8} {exc}")
            _github_annotation("error", distro_id, str(exc))
    return 1 if failed else 0


def cmd_windows(args) -> int:
    if args.action == "open":
        url = open_download_page(args.edition)
        print(f"Opened {url}\nDownload the ISO there, then run:\n"
              "  python -m oneclick.iso_manager windows check <path-to-the-iso>")
        return 0

    # action == "check"
    expected = args.expected
    if expected is None and sys.stdin.isatty():
        print("Open Microsoft's download page, find 'Verify your download', and copy the\n"
              "SHA-256 for YOUR language. Paste it here (or press Enter to skip):")
        expected = input("> ").strip() or None
    if expected:
        try:
            normalize_hash(expected)
        except ValueError as exc:
            print(exc)
            return 1
    result = check_windows_iso(Path(args.file), expected, progress=TerminalProgress())
    print(f"\n  file:     {result.path}  ({human_size(result.size)})")
    print(f"  label:    {result.volume_label or 'not an ISO 9660 image?'}")
    print(f"  SHA-256:  {result.sha256}")
    if result.matches is None:
        print("  No Microsoft value given, so nothing to compare. Compare the line above by eye.")
        return 0
    if result.matches:
        print("  MATCH: this ISO is exactly the file Microsoft published.")
        return 0
    print(f"  NO MATCH (Microsoft: {result.expected}).\n"
          "  Do NOT use this ISO: it is damaged, a different language/version, or was changed.")
    return 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m oneclick.iso_manager",
                                     description="Download and verify official ISO files.")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--dir", help="download folder (default: %(default)s)", default=None)
        p.add_argument("--retries", type=int, default=3, help="network retries (default 3)")
        p.add_argument("--require-signature", action="store_true",
                       help="stop if the GPG signature cannot be checked")

    sub.add_parser("list", help="show supported distros").set_defaults(func=cmd_list)
    p = sub.add_parser("download", help="download and verify an ISO")
    p.add_argument("distro")
    common(p)
    p.set_defaults(func=cmd_download)
    p = sub.add_parser("cached", help="list verified ISOs")
    common(p)
    p.set_defaults(func=cmd_cached)
    p = sub.add_parser("check", help="test catalog links without downloading ISOs")
    p.add_argument("distro", nargs="?")
    common(p)
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("windows", help="Windows ISO: open official page / verify a file")
    p.add_argument("action", choices=["open", "check"])
    p.add_argument("file", nargs="?", help="ISO file (for 'check')")
    p.add_argument("--expected", help="SHA-256 published by Microsoft")
    p.add_argument("--edition", default="windows11")
    p.set_defaults(func=cmd_windows)

    args = parser.parse_args(argv)
    if args.command == "windows" and args.action == "check" and not args.file:
        parser.error("windows check needs the path of the ISO file")
    try:
        return args.func(args)
    except (ChecksumMismatch, SignatureError) as exc:
        print(f"\n!!! {exc}")
        return 2
    except (DownloadCancelled, KeyboardInterrupt):
        print("\nCancelled. Anything downloaded so far is kept: run the same command to continue.")
        return 130
    except IsoManagerError as exc:
        print(f"\nERROR: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
