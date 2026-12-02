# OneClick OS Installer

Prepares fully unattended Windows / Linux / dual-boot installations.
**Current stage: 1 – read-only system detector.**

## Safety rules
- Develop and test ONLY inside virtual machines (VirtualBox / QEMU / VMware).
- Stage 1 never changes anything. All outside programs go through
  `oneclick/utils/safe_run.py`, which only allows read-only tools.

## Run the detector
Requires Python 3.10 or newer. `psutil` is optional (`pip install psutil`).

```
cd oneclick-os-installer
python -m oneclick detect           # tables
python -m oneclick detect --json    # JSON
```

- Windows: run from PowerShell or Command Prompt. If no disks appear,
  open the terminal with "Run as administrator".
- Linux: works as a normal user. `sudo python3 -m oneclick detect` shows a
  few extra details (Secure Boot on some distros, partition table type).

## Run the tests
```
python -m unittest -v
```

See `docs/ROADMAP.md` for the plan and stages.
