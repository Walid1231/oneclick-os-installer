# OneClick OS Installer

Prepares fully unattended Windows / Linux / dual-boot installations.
**Current version: 0.2.** Scans your PC (read-only) and downloads + verifies
official Linux ISOs. Later stages add installation settings, USB creation and dual boot.

## Get the app (Windows)
1. Open this repo's **Releases** page (right side of the repo's main page).
2. Download **OneClickOSInstaller.exe** and put it on your Desktop.
3. Double-click it. The first time, Windows SmartScreen may say
   "Windows protected your PC", because the app isn't signed yet.
   Click **More info → Run anyway**.

The app opens and scans the PC automatically. Use **Copy report** to paste the
result anywhere, or **Save report...** to save it as a file.

## Safety rules
- This version only READS information. It cannot change, format or erase a disk.
- Every outside program goes through `oneclick/utils/safe_run.py`, which only
  allows read-only tools.
- Stages that write to disks will be developed and tested ONLY inside virtual
  machines, and will refuse to run outside a VM during development.

## Download and verify ISOs (terminal, Stage 2)
```
python -m oneclick.iso_manager list                 # Ubuntu, Fedora, Debian, Mint, Windows 11
python -m oneclick.iso_manager download ubuntu      # download + SHA-256 + GPG check
python -m oneclick.iso_manager cached               # what is already downloaded
python -m oneclick.iso_manager check                # are the catalog links still OK?
python -m oneclick.iso_manager windows open         # Microsoft's official page
python -m oneclick.iso_manager windows check C:\Users\you\Downloads\Win11.iso
```
ISOs go to `<your home>/OneClickOS/isos` (change with `--dir` or `ONECLICK_ISO_DIR`).
Interrupted downloads continue where they stopped. For the extra GPG signature check
on Windows, install [Gpg4win](https://gpg4win.org); without it, SHA-256 is still checked.

## For developers
Requires Python 3.10 or newer and `pip install -r requirements.txt`.

```
python -m oneclick detect           # terminal tables (no extra libraries needed)
python -m oneclick detect --json    # same data as JSON
pip install -r requirements-build.txt
python -m oneclick gui              # the program window
python -m unittest -v               # tests
build_exe.bat                       # build the .exe yourself on Windows
```

GitHub builds the .exe automatically (`.github/workflows/build-exe.yml`):
every push to `main` runs the tests on real Linux and Windows machines and builds
the .exe, and every `v*` tag publishes it as a Release.

Log file: `%LOCALAPPDATA%\OneClickOSInstaller\logs\app.log`

See `docs/ROADMAP.md` for the plan and stages.
