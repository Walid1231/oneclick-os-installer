# OneClick OS Installer: Plan and Roadmap

## 1. Tech stack (decision)

**Keep: Python 3.11+ with PySide6 (Qt) for the GUI.** You get one language
for everything, Qt looks native on Windows and Linux, and there's no
JavaScript bridge to debug. Tauri or Electron would add a second language
and a second runtime without giving you anything this app needs.

**Changes and additions, with reasons:**

| # | Change | Why |
|---|--------|-----|
| 1 | **Core library + command line first, GUI last.** The GUI only calls `oneclick.*` functions and never runs commands itself. | You can test every stage in a VM from a terminal, script it, and unit-test it. The GUI becomes a thin layer that can't break the safety logic. |
| 2 | **Plan, then confirm, then execute.** Every stage that writes anything first builds a `Plan` (a list of actions). Dry-run prints the plan, the confirmation screen shows it, and the executor only runs a confirmed plan. | This one pattern gives you dry-run mode, the confirmation screen and the logs all at once. |
| 3 | **All outside commands go through `utils/safe_run.py`.** Read-only commands go through the allow-list. Later, write commands get a separate, smaller allow-list that only the executor may use. | One place to audit. The detector physically can't call `diskpart`, `dd`, `parted` or `Clear-Disk`. |
| 4 | **Disk identity check before any write.** Store disk number, size, model and serial in the plan, and re-check right before executing. | Disk numbers can change after a reboot or when a USB is plugged in. Writing to "Disk 1" when Disk 1 is now a different disk is how data gets lost. |
| 5 | **Development "VM guard".** Destructive actions refuse to run unless the detector says `virtual_machine != None` (overridable later with a deliberate flag). | This enforces your own rule of "test only in VMs". |
| 6 | **USB backend: start Ventoy-style, not raw `dd`.** | Windows ISOs aren't hybrid images, so writing them raw doesn't boot, and `install.wim` is often larger than FAT32's 4 GiB file limit. Ventoy keeps ISOs as plain files and has an auto-install plugin that passes Windows XML, Ubuntu autoinstall and Fedora kickstart files to the installer. One USB can hold Windows and Linux for dual boot. Linux-only raw writing can be added later. |
| 7 | **Libraries:** `psutil` (system info, optional), `requests` (downloads with resume), `hashlib` (SHA-256), `python-gnupg` or `gpg` (signature checks), `Jinja2` (answer-file templates), `PyYAML` (Ubuntu user-data), `PyInstaller` (one .exe later). | All of these are well-known and pure-Python or easy to install. |
| 8 | **Logging:** Python's `logging` module writes to `logs/` with timestamps. | You get "clear progress and logs" for free, and these logs feed the GUI's log panel. |

## 2. Folder structure

```
oneclick-os-installer/
├── README.md              how to run + safety rules
├── requirements.txt       libraries (psutil optional now, PySide6 later)
├── docs/ROADMAP.md        this file
├── oneclick/              the app's Python package (all real code lives here)
│   ├── __init__.py        marks the folder as a package, holds the version
│   ├── __main__.py        command line: "python -m oneclick detect"
│   ├── detector/          STAGE 1 (done): read-only hardware + disk info
│   │   ├── models.py      data "forms": SystemInfo, DiskInfo, PartitionInfo
│   │   ├── linux.py       Linux backend (lsblk, /sys, /proc)
│   │   ├── windows.py     Windows backend (PowerShell Storage cmdlets, registry)
│   │   ├── common.py      shared tables: GPT type IDs, VM name hints
│   │   └── report.py      prints the terminal tables
│   ├── iso_manager/       STAGE 2 (done): catalog.json, resumable download, SHA-256 + GPG check, cache
│   ├── answerfiles/       STAGE 3: fills templates -> autounattend.xml / user-data / ks.cfg / preseed.cfg
│   ├── safety/            STAGE 4: Plan objects, dry-run, confirmation text, disk-identity + VM guard
│   ├── usb/               STAGE 5: builds the bootable USB
│   ├── planner/           STAGE 6: partition layouts for Windows / Linux / dual boot
│   ├── gui/               PySide6 window (Stage 1b, done): only calls the modules above
│   └── utils/
│       ├── safe_run.py    the ONLY way to start outside programs (allow-list)
│       └── units.py       bytes -> "476.9 GiB"
├── templates/             answer-file templates (*.j2)        [Stage 3]
├── oneclick_app.py        starting point for the .exe
├── build_exe.bat          build the .exe yourself on Windows
├── requirements-build.txt PySide6 + PyInstaller
├── .github/workflows/     GitHub builds + tests the .exe on real Windows
├── tests/                 automatic tests + fixtures (saved sample outputs)
├── vm/                    scripts to create test VMs (QEMU + OVMF, VirtualBox)  [Stage 3+]
└── logs/                  run logs (not committed to git)
```

## 3. Roadmap

Stages are ordered from **safest to most dangerous**. That's slightly different
from your list: the answer-file generator now comes *before* the USB creator,
because it only writes text files, and you can test unattended installs in a VM
by attaching the ISO plus the answer file, with no USB needed.

| Stage | What it builds | What it is allowed to write | Done when |
|---|---|---|---|
| **1. Detector** ✅ | Reads OS, boot mode, Secure Boot, CPU, RAM, disks, partitions | Nothing | `python -m oneclick detect` shows correct tables in a Windows VM and a Linux VM (UEFI and BIOS), and all tests pass |
| **1b. App window + .exe** ✅ | PySide6 window with the 5 steps (only "Scan this PC" active). GitHub Actions builds `OneClickOSInstaller.exe` and publishes it on every `v*` tag | Only its own log file | The .exe opens from the Desktop and shows the scan. Each later stage switches on its step in the same window |
| **2. ISO manager** ✅ | `catalog.json`, resumable download, SHA-256 check, GPG signature check, cache, Windows ISO check | Only the ISO folder (`~/OneClickOS/isos`) | Ubuntu, Fedora and Debian ISOs download and verify. A corrupted file is rejected. Windows uses the official Microsoft ISO that the user downloads or points to |
| **3. Answer-file generator** | Templates and a form (user, password, language, timezone, disk layout), producing `autounattend.xml`, Ubuntu `user-data`, Fedora `ks.cfg` and Debian `preseed.cfg` | Only an `output/` folder | Each file installs its OS **in a VM with no questions asked**. Windows XML validates. Passwords are never logged |
| **4. Safety layer** | `Plan` / `Action` classes, dry-run printer, confirmation text listing every disk and partition, disk-identity re-check, VM guard, backup warning | Nothing (it guards the others) | Every later stage can only write through a confirmed `Plan`, and tests prove that a changed disk aborts the run |
| **5. USB creator** | Ventoy-style USB: install Ventoy, copy ISOs and answer files, write `ventoy.json` | **Only a removable disk that isn't the system disk** | Tested first on a disk-image file, then on a USB passed through to a VM. That USB boots in a UEFI VM and installs unattended |
| **6. Dual-boot logic** | Partition planner: shrink Windows, keep the EFI partition, place Linux in free space, GRUB with os-prober, Windows first then Linux | Plans only. Execution happens through the installers' own answer files | Dual boot works in a VM in both cases: from an empty disk, and from an existing Windows install. Both OSes boot from the GRUB menu |
| **7. GUI polish + packaging** | Finished wizard flow, progress bar, log panel, Linux AppImage, code signing (the window and the .exe already exist from Stage 1b) | Same as the stages it calls | A beginner can go from launch to a ready USB in a VM in about 5 clicks |

**Known hard spots to plan for:**
- **Dual boot from an empty disk needs two installer runs** (Windows first, then Linux). Fully "boot the USB once" needs Windows' first-logon step to reboot back into the USB. This is doable, but it's the trickiest part, so it's Stage 6.
- **Secure Boot + Ventoy:** on real PCs with Secure Boot on, Ventoy needs a one-time key enrollment (MOK). The detector already reports Secure Boot so the GUI can warn the user.
- **Windows 11 requirements** (TPM 2.0, Secure Boot): in VMs, enable a virtual TPM (VirtualBox 7+ or QEMU with swtpm). Activation is never bypassed.
- **ISO links change:** URLs live in `oneclick/iso_manager/catalog.json`, not in the code, and GitHub checks every link each Monday (`catalog-check` job).
