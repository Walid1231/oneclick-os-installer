"""
__main__.py - Lets you run the app from a terminal:

    python -m oneclick detect           # show the tables
    python -m oneclick detect --json    # same data as JSON (the GUI will use this later)
"""

from __future__ import annotations

import argparse   # reads command-line options like "detect" and "--json"
import json
import sys

from .detector import detect_system, render_report


def main() -> int:
    # Describe the commands the program understands.
    parser = argparse.ArgumentParser(prog="oneclick", description="OneClick OS Installer")
    sub = parser.add_subparsers(dest="command", required=True)

    detect = sub.add_parser("detect", help="show system information (read-only)")
    detect.add_argument("--json", action="store_true", help="print JSON instead of tables")

    args = parser.parse_args()   # read what the user typed

    if args.command == "detect":
        info = detect_system()   # collect the information (reads only)
        if args.json:
            print(json.dumps(info.to_dict(), indent=2))
        else:
            print(render_report(info))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())   # the number returned becomes the program's exit code
