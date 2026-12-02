"""
models.py - The "shapes" of the information the detector collects.

Think of these classes as empty forms. The Linux and Windows detectors
fill in the same forms, so the rest of the app (the table printer now,
the GUI and the partition planner later) never needs to care which
operating system the data came from.

We use Python "dataclasses": a short way to write a class that mostly
just holds values (like a struct in C).
"""

# "annotations" lets us write type hints such as list[PartitionInfo]
# even on older Python versions.
from __future__ import annotations

# dataclass = decorator that writes __init__ / __repr__ for us.
# field = lets us give a list a safe default value (an empty list).
# asdict = turns a dataclass (and everything inside it) into a plain dict,
#          which we need for the --json output.
from dataclasses import asdict, dataclass, field

# Optional[int] means "an int, or None if we could not find out".
from typing import Optional


@dataclass
class PartitionInfo:
    """One partition (a slice of a disk), e.g. /dev/sda1 or Windows C:."""

    name: str                      # e.g. "/dev/nvme0n1p1" or "Disk 0 Part 2 (C:)"
    size_bytes: int                # total size of the partition in bytes
    filesystem: Optional[str]      # e.g. "ntfs", "vfat", "ext4"; None if unformatted/unknown
    mount_point: Optional[str]     # where it is "attached": "/", "/boot/efi", "C:\\"; None if not mounted
    free_bytes: Optional[int]      # free space inside the filesystem; None if not mounted
    label: Optional[str] = None    # the human name given to the filesystem, e.g. "Windows"
    role: Optional[str] = None     # what the partition is FOR, e.g. "EFI System", "Microsoft reserved"


@dataclass
class DiskInfo:
    """One whole physical (or virtual) disk, e.g. /dev/sda or Windows Disk 0."""

    name: str                          # e.g. "/dev/sda" or "Disk 0"
    model: Optional[str]               # manufacturer model string, e.g. "Samsung SSD 970 EVO"
    size_bytes: int                    # total disk size in bytes
    disk_type: str                     # "NVMe", "SSD", "HDD", "USB", "Virtual" or "Unknown"
    bus: Optional[str]                 # how it is connected: "NVME", "SATA", "USB", "VIRTIO"...
    partition_table: str               # "GPT", "MBR", "None" or "Unknown"
    is_removable: bool = False         # True for USB sticks / SD cards
    is_system_disk: bool = False       # True if the CURRENTLY RUNNING OS lives on this disk
    unallocated_bytes: Optional[int] = None  # space not used by any partition (for dual boot later)
    partitions: list[PartitionInfo] = field(default_factory=list)  # the partitions on this disk


@dataclass
class SystemInfo:
    """Everything the detector found about the whole computer."""

    os_name: str                       # e.g. "Windows 11 Pro" or "Ubuntu 24.04.1 LTS"
    os_version: str                    # e.g. "10.0.22631" or kernel "6.8.0-45-generic"
    architecture: str                  # e.g. "x86_64" / "AMD64"
    boot_mode: str                     # "UEFI", "Legacy BIOS" or "Unknown"
    secure_boot: str                   # "On", "Off", or "Unknown (reason)"
    cpu_model: str                     # e.g. "Intel(R) Core(TM) i5-8250U CPU @ 1.60GHz"
    cpu_cores: Optional[int]           # physical cores
    cpu_threads: Optional[int]         # logical processors (cores x hyper-threads)
    ram_bytes: Optional[int]           # installed RAM visible to the OS, in bytes
    is_admin: bool                     # are we running as Administrator / root?
    virtual_machine: Optional[str]     # e.g. "VirtualBox", "QEMU/KVM"; None = looks like real hardware
    disks: list[DiskInfo] = field(default_factory=list)   # every disk we found
    warnings: list[str] = field(default_factory=list)     # things we could not read, and why

    def to_dict(self) -> dict:
        """Convert everything (including nested disks/partitions) to plain dicts."""
        return asdict(self)
