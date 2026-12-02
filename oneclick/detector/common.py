"""
common.py - Lookup tables and helpers shared by the Linux and Windows detectors.
"""

from __future__ import annotations

from typing import Iterable, Optional

# ---------------------------------------------------------------------------
# Every GPT partition carries a "type GUID": a long ID that says what the
# partition is for. The bootloader and installers look at this ID, not at
# the partition's name. These are the ones we care about for this project.
# ---------------------------------------------------------------------------
GPT_TYPE_NAMES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI System",          # holds bootloaders (FAT32)
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft reserved",  # MSR, 16 MiB, no filesystem
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Basic data",          # normal Windows data (C:, D:)
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows Recovery",    # WinRE recovery tools
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux filesystem",    # ext4, btrfs, xfs ...
    "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f": "Linux swap",          # Linux swap space
    "4f68bce3-e8cd-4db1-96e7-fbcaf984b709": "Linux root (x86-64)", # newer "discoverable" root type
    "21686148-6449-6e6f-744e-656564454649": "BIOS boot",           # GRUB on GPT disks with legacy BIOS
}

# Words that appear in hardware names when we are inside a virtual machine.
# Left side: text to look for (lower-case). Right side: friendly name.
VM_KEYWORDS = [
    ("virtualbox", "VirtualBox"),
    ("vbox", "VirtualBox"),
    ("vmware", "VMware"),
    ("qemu", "QEMU/KVM"),
    ("kvm", "QEMU/KVM"),
    ("standard pc (q35", "QEMU/KVM"),   # QEMU's default machine name
    ("standard pc (i440fx", "QEMU/KVM"),
    ("virtual machine", "Hyper-V"),     # Microsoft Hyper-V reports "Virtual Machine"
    ("xen", "Xen"),
    ("bochs", "Bochs"),
    ("parallels", "Parallels"),
]

# systemd-detect-virt prints short codes; translate them to friendly names.
SYSTEMD_VIRT_NAMES = {
    "oracle": "VirtualBox",
    "vmware": "VMware",
    "kvm": "QEMU/KVM",
    "qemu": "QEMU/KVM",
    "microsoft": "Hyper-V",
    "xen": "Xen",
    "parallels": "Parallels",
    "bochs": "Bochs",
}


def gpt_type_name(guid: Optional[str]) -> Optional[str]:
    """Turn a GPT type GUID (with or without {braces}) into a readable name."""
    if not guid:
        return None
    # Windows writes "{C12A7328-...}", Linux writes "c12a7328-...": normalise both.
    clean = guid.strip().strip("{}").lower()
    return GPT_TYPE_NAMES.get(clean)


def guess_vm(texts: Iterable[Optional[str]]) -> Optional[str]:
    """Look through hardware name strings and guess which VM software we are in."""
    # Glue all non-empty strings together in lower case, so one search covers all.
    haystack = " ".join(t for t in texts if t).lower()
    for keyword, friendly in VM_KEYWORDS:
        if keyword in haystack:
            return friendly
    return None  # no VM keyword found -> probably real hardware


def as_list(value) -> list:
    """PowerShell sometimes gives one object instead of a list of one. Always return a list."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]
