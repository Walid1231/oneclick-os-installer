"""
linux.py - Read-only system detector for Linux.

Where the information comes from (all of these are READ, never written):
  /etc/os-release              -> distro name and version
  /sys/firmware/efi            -> exists only when the PC booted in UEFI mode
  /sys/firmware/efi/efivars/   -> UEFI variables; "SecureBoot-..." holds the Secure Boot state
  /proc/cpuinfo, /proc/meminfo -> CPU model and RAM size
  lsblk --json                 -> disks, partitions, filesystems, mount points
  os.statvfs(mount_point)      -> free space inside a mounted filesystem

The parsing (parse_lsblk) is kept separate from the running (detect_linux),
so we can test the parsing with saved sample output - no real disks needed.
"""

from __future__ import annotations

import json        # lsblk can print JSON; this turns it into Python dicts/lists
import os          # os.statvfs (free space), os.geteuid (are we root?), os.cpu_count
import platform    # platform.release() = kernel version, platform.machine() = x86_64
from pathlib import Path   # a friendly way to work with file paths
from typing import Callable, Optional

from ..utils.safe_run import CommandFailed, ReadOnlyViolation, run_readonly
from .common import SYSTEMD_VIRT_NAMES, gpt_type_name, guess_vm
from .models import DiskInfo, PartitionInfo, SystemInfo

# The UEFI variable that stores Secure Boot on/off. The long code is the
# standard "EFI global variable" GUID defined by the UEFI specification.
SECURE_BOOT_VAR = Path(
    "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
)

# Columns we ask lsblk for. Newer lsblk versions support all of them.
LSBLK_COLUMNS_FULL = (
    "NAME,PATH,SIZE,TYPE,RM,ROTA,TRAN,MODEL,PTTYPE,PARTTYPE,PARTTYPENAME,"
    "FSTYPE,LABEL,MOUNTPOINT,FSAVAIL"
)
# Fallback for older lsblk (e.g. old Debian/CentOS) that lacks some columns.
LSBLK_COLUMNS_BASIC = "NAME,SIZE,TYPE,RM,ROTA,TRAN,MODEL,PTTYPE,PARTTYPE,FSTYPE,LABEL,MOUNTPOINT"

# Mount points that mean "the running Linux lives here".
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/efi"}


# ===========================================================================
# Small helpers
# ===========================================================================

def _to_bool(value) -> bool:
    """lsblk gives true/false in new versions, "1"/"0" in old ones. Accept both."""
    if isinstance(value, bool):
        return value
    return str(value).strip() in ("1", "true", "True")


def _to_int(value) -> Optional[int]:
    """Turn a number or numeric string into int; None stays None."""
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _statvfs_free(mount_point: str) -> Optional[int]:
    """Ask the kernel how many bytes are free in the filesystem mounted at mount_point."""
    try:
        stats = os.statvfs(mount_point)            # read-only query, changes nothing
        return stats.f_bavail * stats.f_frsize     # free blocks (for normal users) x block size
    except OSError:
        return None                                # e.g. no permission, or not a real filesystem


# ===========================================================================
# Operating system, boot mode, Secure Boot, CPU, RAM, VM
# ===========================================================================

def _os_name() -> str:
    """Read the distro's friendly name, e.g. 'Ubuntu 24.04.1 LTS'."""
    try:
        # Python 3.10+ can read /etc/os-release for us.
        info = platform.freedesktop_os_release()
        return info.get("PRETTY_NAME") or info.get("NAME") or "Linux"
    except (OSError, AttributeError):
        return "Linux (unknown distribution)"


def _boot_mode() -> str:
    """
    The Linux kernel creates /sys/firmware/efi ONLY when the machine was
    started by UEFI firmware. If the folder is missing, it was legacy BIOS.
    """
    return "UEFI" if Path("/sys/firmware/efi").is_dir() else "Legacy BIOS"


def _secure_boot(boot_mode: str, warnings: list[str]) -> str:
    """Find out whether Secure Boot is enabled."""
    # Secure Boot is a UEFI feature; legacy BIOS cannot have it.
    if boot_mode != "UEFI":
        return "Off (legacy BIOS has no Secure Boot)"

    # Method 1: read the UEFI variable file directly.
    # Its first 4 bytes are "attributes"; the 5th byte is the value: 1 = on, 0 = off.
    try:
        data = SECURE_BOOT_VAR.read_bytes()
        if len(data) >= 5:
            return "On" if data[4] == 1 else "Off"
    except OSError:
        pass  # file missing or not readable -> try method 2

    # Method 2: ask the 'mokutil' tool (installed on Ubuntu/Fedora by default).
    try:
        out = run_readonly(["mokutil", "--sb-state"]).lower()
        if "enabled" in out:
            return "On"
        if "disabled" in out:
            return "Off"
    except (CommandFailed, ReadOnlyViolation):
        pass

    warnings.append("Secure Boot state could not be read (try running with sudo).")
    return "Unknown"


def _cpu_info() -> tuple[str, Optional[int], Optional[int]]:
    """Return (cpu model name, physical cores, logical threads)."""
    # Note: we do NOT use platform.processor() here - on Linux it secretly runs
    # the 'uname' program, and our rule is: only allow-listed programs may run.
    model = "Unknown CPU"
    core_ids = set()                                # pairs (physical id, core id) = distinct cores
    physical_id = core_id = None
    try:
        # /proc/cpuinfo has one block of "key : value" lines per logical CPU.
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            key, _, value = line.partition(":")     # split "model name : Intel..." at the colon
            key, value = key.strip(), value.strip()
            if key == "model name" and model == "Unknown CPU":
                model = value                        # first "model name" line is enough
            elif key == "physical id":
                physical_id = value                  # which CPU socket
            elif key == "core id":
                core_id = value                      # which core inside that socket
                core_ids.add((physical_id, core_id))
    except OSError:
        pass

    threads = os.cpu_count()                         # logical processors
    cores: Optional[int] = len(core_ids) or None     # None if cpuinfo had no core ids

    # psutil (optional library) knows physical cores more reliably.
    try:
        import psutil  # imported here so the detector still works without psutil
        cores = psutil.cpu_count(logical=False) or cores
    except ImportError:
        pass
    return model, cores, threads


def _ram_bytes() -> Optional[int]:
    """Total RAM in bytes."""
    try:
        import psutil
        return int(psutil.virtual_memory().total)
    except ImportError:
        pass
    try:
        # Without psutil: /proc/meminfo line "MemTotal:  16314412 kB".
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024   # kB -> bytes
    except (OSError, ValueError, IndexError):
        pass
    return None


def _virtual_machine() -> Optional[str]:
    """Return the VM software name if we are inside a VM, else None."""
    # Method 1: systemd's own detector. "--vm" ignores containers like Docker.
    try:
        out = run_readonly(["systemd-detect-virt", "--vm"]).strip().lower()
        if out and out != "none":
            return SYSTEMD_VIRT_NAMES.get(out, out)
    except (CommandFailed, ReadOnlyViolation):
        pass  # exits with code 1 and prints "none" on real hardware -> fall through

    # Method 2: read the hardware names the firmware reports (DMI/SMBIOS).
    texts = []
    for name in ("sys_vendor", "product_name", "board_vendor", "bios_vendor"):
        try:
            texts.append(Path("/sys/class/dmi/id", name).read_text().strip())
        except OSError:
            pass
    return guess_vm(texts)


# ===========================================================================
# Disks and partitions (the important part)
# ===========================================================================

def _run_lsblk(warnings: list[str]) -> Optional[dict]:
    """Run lsblk and return its JSON as a dict. Tries a smaller column set on old systems."""
    for columns in (LSBLK_COLUMNS_FULL, LSBLK_COLUMNS_BASIC):
        try:
            # -J = JSON output, -b = sizes in plain bytes, -o = which columns
            text = run_readonly(["lsblk", "-J", "-b", "-o", columns])
            return json.loads(text)
        except (CommandFailed, ReadOnlyViolation, json.JSONDecodeError) as exc:
            last_error = exc  # remember the error and try the next column set
    warnings.append(f"Could not list disks with lsblk: {last_error}")
    return None


def _first_mounted(dev: dict) -> tuple[Optional[str], Optional[str], Optional[int]]:
    """
    Some partitions hold a "container" (LUKS encryption or LVM) and the real
    filesystem sits one level deeper. Walk down the tree and return the first
    (fstype, mountpoint, fsavail) that is actually mounted.
    """
    if dev.get("mountpoint"):
        return dev.get("fstype"), dev.get("mountpoint"), _to_int(dev.get("fsavail"))
    for child in dev.get("children") or []:
        found = _first_mounted(child)
        if found[1]:
            return found
    return None, None, None


def _disk_type(dev: dict) -> str:
    """Decide NVMe / SSD / HDD / USB / Virtual from what lsblk tells us."""
    name = (dev.get("name") or "").lower()
    tran = (dev.get("tran") or "").lower()       # transport/bus: nvme, sata, usb, virtio ...
    model = (dev.get("model") or "").lower()
    if tran == "usb":
        return "USB"
    # Virtual disks inside a VM (VirtualBox shows model "VBOX HARDDISK").
    if tran == "virtio" or guess_vm([model]) or name.startswith(("vd", "xvd")):
        return "Virtual"
    if tran == "nvme" or name.startswith("nvme"):
        return "NVMe"
    if "rota" in dev:
        # ROTA = "rotational": True means spinning platters (HDD), False means SSD.
        return "HDD" if _to_bool(dev.get("rota")) else "SSD"
    return "Unknown"


def parse_lsblk(
    data: dict,
    free_space_lookup: Optional[Callable[[str], Optional[int]]] = None,
) -> list[DiskInfo]:
    """
    Turn lsblk's JSON into a list of DiskInfo objects.

    data              - the dict from json.loads(lsblk output)
    free_space_lookup - function(mount_point) -> free bytes; used when lsblk
                        is too old to report FSAVAIL. Tests can pass a fake one.
    """
    disks: list[DiskInfo] = []

    for dev in data.get("blockdevices", []):
        # We only want whole disks, not partitions or CD-ROMs ("rom").
        if dev.get("type") != "disk":
            continue
        name = dev.get("name") or ""
        # Skip RAM-based pseudo-disks: zram (compressed swap), ram, loop (mounted files/snaps).
        if name.startswith(("zram", "ram", "loop")):
            continue
        size = _to_int(dev.get("size")) or 0
        if size == 0:
            continue  # empty card reader slots show up as 0-byte disks

        path = dev.get("path") or f"/dev/{name}"

        # Partition table: lsblk says "gpt" or "dos" (dos = MBR).
        pttype = (dev.get("pttype") or "").lower()
        children = dev.get("children") or []
        partitions_raw = [c for c in children if c.get("type") == "part"]
        if pttype == "gpt":
            table = "GPT"
        elif pttype == "dos":
            table = "MBR"
        elif not partitions_raw and (dev.get("fstype") or dev.get("mountpoint")):
            table = "None"     # filesystem written straight onto the disk, no partition table
        elif not partitions_raw:
            table = "None"     # brand new, empty disk
        else:
            table = "Unknown"  # has partitions but lsblk could not tell (try sudo)

        partitions: list[PartitionInfo] = []
        for part in partitions_raw:
            # Look inside LUKS/LVM containers for the real mounted filesystem.
            inner_fs, mount, avail = _first_mounted(part)
            fstype = part.get("fstype")
            if inner_fs and inner_fs != fstype:
                fstype = f"{fstype} > {inner_fs}" if fstype else inner_fs
            # Free space: prefer lsblk's FSAVAIL, otherwise ask the kernel.
            if avail is None and mount and not mount.startswith("[") and free_space_lookup:
                avail = free_space_lookup(mount)   # "[SWAP]" is not a folder, so skip it
            # Role: lsblk's readable type name, or translate the GPT GUID ourselves.
            role = part.get("parttypename") or gpt_type_name(part.get("parttype"))
            partitions.append(
                PartitionInfo(
                    name=part.get("path") or f"/dev/{part.get('name')}",
                    size_bytes=_to_int(part.get("size")) or 0,
                    filesystem=fstype,
                    mount_point=mount,
                    free_bytes=avail,
                    label=part.get("label"),
                    role=role,
                )
            )

        # Whole-disk filesystem (no partition table): show the disk itself as one "partition".
        if not partitions and (dev.get("fstype") or dev.get("mountpoint")):
            mount = dev.get("mountpoint")
            avail = _to_int(dev.get("fsavail"))
            if avail is None and mount and free_space_lookup:
                avail = free_space_lookup(mount)
            partitions.append(
                PartitionInfo(
                    name=path,
                    size_bytes=size,
                    filesystem=dev.get("fstype"),
                    mount_point=mount,
                    free_bytes=avail,
                    label=dev.get("label"),
                    role="Whole disk (no partition table)",
                )
            )

        # Unallocated space = disk size minus all partitions. Values under 2 MiB
        # are just alignment gaps and GPT headers, so we round them to 0.
        unallocated = None
        if table in ("GPT", "MBR"):
            used = sum(p.size_bytes for p in partitions)
            gap = max(size - used, 0)
            unallocated = gap if gap >= 2 * 1024 * 1024 else 0
        elif table == "None" and not partitions:
            unallocated = size  # completely empty disk

        # Is the running OS on this disk? (Important later: we must never wipe it by accident.)
        mounts = {p.mount_point for p in partitions if p.mount_point}
        is_system = bool(mounts & SYSTEM_MOUNTS)

        disks.append(
            DiskInfo(
                name=path,
                model=(dev.get("model") or "").strip() or None,
                size_bytes=size,
                disk_type=_disk_type(dev),
                bus=(dev.get("tran") or "").upper() or None,
                partition_table=table,
                is_removable=_to_bool(dev.get("rm")),
                is_system_disk=is_system,
                unallocated_bytes=unallocated,
                partitions=partitions,
            )
        )
    return disks


# ===========================================================================
# Main entry point for Linux
# ===========================================================================

def detect_linux() -> SystemInfo:
    """Collect everything on a Linux machine. Reads only, changes nothing."""
    warnings: list[str] = []
    boot_mode = _boot_mode()
    cpu_model, cores, threads = _cpu_info()
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0   # root = Linux administrator

    data = _run_lsblk(warnings)
    disks = parse_lsblk(data, free_space_lookup=_statvfs_free) if data else []

    # Without root, lsblk sometimes cannot see the partition table type.
    if not is_root and any(d.partition_table == "Unknown" for d in disks):
        warnings.append("Some partition tables show 'Unknown'. Run with sudo to see them.")

    return SystemInfo(
        os_name=_os_name(),
        os_version=f"kernel {platform.release()}",
        architecture=platform.machine(),
        boot_mode=boot_mode,
        secure_boot=_secure_boot(boot_mode, warnings),
        cpu_model=cpu_model,
        cpu_cores=cores,
        cpu_threads=threads,
        ram_bytes=_ram_bytes(),
        is_admin=is_root,
        virtual_machine=_virtual_machine(),
        disks=disks,
        warnings=warnings,
    )
