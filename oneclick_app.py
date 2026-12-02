"""
oneclick_app.py - Starting point for the Windows .exe (and for double-click runs).

PyInstaller turns THIS file plus the oneclick folder into OneClickOSInstaller.exe.
You can also run it directly:  python oneclick_app.py
"""

import sys

from oneclick.gui.app import main

if __name__ == "__main__":
    sys.exit(main())   # main() returns 0 when the window is closed normally
