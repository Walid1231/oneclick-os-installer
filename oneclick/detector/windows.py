"""
windows.py - Read-only system detector for Windows 10/11.

Where the information comes from (all READ-only):
  GetFirmwareType() (Windows API)   -> UEFI or legacy BIOS
  Registry ...\\SecureBoot\\State    -> Secure Boot on/off (no admin needed)
  PowerShell Storage cmdlets:
     Get-Disk         -> disks, size, GPT/MBR, bus type
     Get-PhysicalDisk -> SSD / HDD media type
     Get-Partition    -> partitions, size, drive letter, GPT type
     Get-Volume       -> filesystem (NTFS/FAT32), free space
  Get-CimInstance (WMI) -> Windows edition, CPU, RAM, PC maker/model

All PowerShell work is done by ONE script that prints JSON. Python then
reads that JSON in parse_windows_json(). Keeping parsing separate means we
can test it on Linux with a saved sample (tests/fixtures/windows_sample.json).
"""

from __future__ import annotations

import json
import os
import platform
import shutil
from typing import Optional

from ..utils.safe_run import CommandFailed, ReadOnlyViolation, encode_powershell, run_readonly
from .common import as_list, gpt_type_name, guess_vm
from .models import DiskInfo, PartitionInfo, SystemInfo

# ---------------------------------------------------------------------------
# The PowerShell script. It only uses Get-*, Where-*, Select-*, Measure-*
# and ConvertTo-Json, so safe_run.py will allow it.
# [string] / [int64] / [bool] force each value into a simple type so the
# JSON is predictable.
# ---------------------------------------------------------------------------
POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$os  = Get-CimInstance -ClassName Win32_OperatingSystem
$cs  = Get-CimInstance -ClassName Win32_ComputerSystem
$cpu = @(Get-CimInstance -ClassName Win32_Processor)
$physical = @(Get-PhysicalDisk -ErrorAction SilentlyContinue)
$disks = foreach ($d in @(Get-Disk)) {
    $pd = $physical | Where-Object { $_.DeviceId -eq [string]$d.Number } | Select-Object -First 1
    $parts = foreach ($p in @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue)) {
        $v = $p | Get-Volume -ErrorAction SilentlyContinue
        [pscustomobject]@{
            Number        = [int]$p.PartitionNumber
            Size          = [int64]$p.Size
            Type          = [string]$p.Type
            GptType       = [string]$p.GptType
            DriveLetter   = [string]$p.DriveLetter
            IsSystem      = [bool]$p.IsSystem
            IsBoot        = [bool]$p.IsBoot
            FileSystem    = if ($v) { [string]$v.FileSystem } else { $null }
            Label         = if ($v) { [string]$v.FileSystemLabel } else { $null }
            SizeRemaining = if ($v) { [int64]$v.SizeRemaining } else { $null }
        }
    }
    [pscustomobject]@{
        Number            = [int]$d.Number
        FriendlyName      = [string]$d.FriendlyName
        Size              = [int64]$d.Size
        PartitionStyle    = [string]$d.PartitionStyle
        BusType           = [string]$d.BusType
        IsBoot            = [bool]$d.IsBoot
        IsSystem          = [bool]$d.IsSystem
        LargestFreeExtent = [int64]$d.LargestFreeExtent
        MediaType         = if ($pd) { [string]$pd.MediaType } else { $null }
        Partitions        = @($parts)
    }
}
[pscustomobject]@{
    OsCaption      = [string]$os.Caption
    OsVersion      = [string]$os.Version
    OsArchitecture = [string]$os.OSArchitecture
    FirmwareType   = [string]$env:firmware_type
    Manufacturer   = [string]$cs.Manufacturer
    Model          = [string]$cs.Model
    TotalRam       = [int64]$cs.TotalPhysicalMemory
    CpuName        = [string]$cpu[0].Name
    CpuCores       = [int](($cpu | Measure-Object -Property NumberOfCores -Sum).Sum)
    CpuThreads     = [int](($cpu | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum)
    Disks          = @($disks)
} | ConvertTo-Json -Depth 6 -Compress
"""

# ---------------------------------------------------------------------------
# Windows stores some answers as numbers. Depending on the PowerShell
# version we may get the number ("2") or the word ("GPT"), so we map both.
# ---------------------------------------------------------------------------
PARTITION_STYLES = {"0": "None", "1": "MBR", "2": "GPT", "raw": "None", "mbr": "MBR", "gpt": "GPT"}
MEDIA_TYPES = {"0": None, "3": "HDD", "4": "SSD", "5": "SCM", "hdd": "HDD", "ssd": "SSD",
               "scm": "SCM", "unspecified": None}
BUS_TYPES = {"1": "SCSI", "3": "ATA", "7": "USB", "8": "RAID", "10": "SAS", "11": "SATA",
             "12": "SD", "13": "MMC", "15": "File-backed", "17": "NVMe"}


def _norm(value) -> str:
    """Lower-case, trimmed text version of any value (None -> "")."""
    return "" if value is None else str(value).strip().lower()


def _disk_type(bus: Optional[str], media: Optional[str], name: str) -> str:
    """Decide NVMe / SSD / HDD / USB / Virtual from bus + media type + model name."""
    if bus == "USB":
        return "USB"
    if guess_vm([name]) or "virtual" in name.lower():
        return "Virtual"           # e.g. "VBOX HARDDISK", "QEMU HARDDISK", "Msft Virtual Disk"
    if bus == "NVMe":
        return "NVMe"
    if media in ("SSD", "HDD"):
        return media
    return "Unknown"


def parse_windows_json(data: dict) -> tuple[dict, list[DiskInfo]]:
    """
    Turn the JSON printed by POWERSHELL_SCRIPT into (basic_info, disks).
    basic_info is a small dict with OS/CPU/RAM fields; disks is a list of DiskInfo.
    """
    disks: list[DiskInfo] = []
    for d in as_list(data.get("Disks")):
        number = d.get("Number")
        friendly = (d.get("FriendlyName") or "").strip()

        # Turn "2" / "GPT" into "GPT", "1" / "MBR" into "MBR", "0" / "RAW" into "None".
        table = PARTITION_STYLES.get(_norm(d.get("PartitionStyle")), "Unknown")
        bus_raw = _norm(d.get("BusType"))
        bus = BUS_TYPES.get(bus_raw) or (str(d.get("BusType")).strip() or None)
        if bus and bus.lower() == "nvme":
            bus = "NVMe"
        if bus and bus.lower() == "usb":
            bus = "USB"
        media = MEDIA_TYPES.get(_norm(d.get("MediaType")))

        partitions: list[PartitionInfo] = []
        for p in as_list(d.get("Partitions")):
            # DriveLetter is an empty char ("\u0000") when the partition has no letter.
            letter = (p.get("DriveLetter") or "").replace("\x00", "").strip()
            mount = f"{letter}:\\" if letter else None
            # Name like "Disk 0 Part 3 (C:)".
            name = f"Disk {number} Part {p.get('Number')}" + (f" ({letter}:)" if letter else "")
            # Role: from the GPT type GUID if possible, else Windows' own "Type" word.
            role = gpt_type_name(p.get("GptType")) or (p.get("Type") or None)
            if p.get("IsBoot") and role:
                role += " [Windows is here]"     # IsBoot = partition holding the running Windows
            partitions.append(
                PartitionInfo(
                    name=name,
                    size_bytes=int(p.get("Size") or 0),
                    filesystem=(p.get("FileSystem") or None),
                    mount_point=mount,
                    free_bytes=p.get("SizeRemaining"),
                    label=(p.get("Label") or None),
                    role=role,
                )
            )

        # LargestFreeExtent = biggest block of unpartitioned space on the disk.
        free_extent = d.get("LargestFreeExtent")
        disks.append(
            DiskInfo(
                name=f"Disk {number}",
                model=friendly or None,
                size_bytes=int(d.get("Size") or 0),
                disk_type=_disk_type(bus, media, friendly),
                bus=bus.upper() if bus else None,
                partition_table=table,
                is_removable=(bus == "USB"),
                is_system_disk=bool(d.get("IsBoot") or d.get("IsSystem")),
                unallocated_bytes=int(free_extent) if free_extent is not None else None,
                partitions=partitions,
            )
        )

    basic = {
        "os_name": (data.get("OsCaption") or "Windows").replace("Microsoft ", ""),
        "os_version": data.get("OsVersion") or platform.version(),
        "architecture": data.get("OsArchitecture") or platform.machine(),
        "firmware_type": data.get("FirmwareType") or "",
        "cpu_model": (data.get("CpuName") or "Unknown CPU").strip(),
        "cpu_cores": data.get("CpuCores"),
        "cpu_threads": data.get("CpuThreads"),
        "ram_bytes": data.get("TotalRam"),
        "vm": guess_vm([data.get("Manufacturer"), data.get("Model")]),
    }
    return basic, disks


# ===========================================================================
# Things Python can read directly through Windows APIs (no PowerShell)
# ===========================================================================

def _firmware_type() -> Optional[str]:
    """Ask Windows itself: GetFirmwareType() returns 1 = BIOS, 2 = UEFI."""
    try:
        import ctypes
        value = ctypes.c_uint(0)                                 # a box for the answer
        ok = ctypes.windll.kernel32.GetFirmwareType(ctypes.byref(value))
        if ok:
            return {1: "Legacy BIOS", 2: "UEFI"}.get(value.value)
    except (AttributeError, OSError):
        pass                                                     # very old Windows or not Windows
    return None


def _secure_boot_registry() -> Optional[bool]:
    """Read Secure Boot from the registry (opened READ-only). None = key not there."""
    try:
        import winreg
        path = r"SYSTEM\CurrentControlSet\Control\SecureBoot\State"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as key:
            value, _type = winreg.QueryValueEx(key, "UEFISecureBootEnabled")
            return bool(value)
    except (ImportError, OSError):
        return None


def _is_admin() -> bool:
    """True if Python was started with 'Run as administrator'."""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


# ===========================================================================
# Main entry point for Windows
# ===========================================================================

def detect_windows() -> SystemInfo:
    """Collect everything on a Windows machine. Reads only, changes nothing."""
    warnings: list[str] = []

    # Prefer Windows PowerShell 5.1 (always installed); fall back to PowerShell 7.
    shell = "powershell" if shutil.which("powershell") else "pwsh"
    basic: dict = {}
    disks: list[DiskInfo] = []
    try:
        text = run_readonly(
            # -NoProfile: ignore the user's startup scripts; -NonInteractive: never wait for input;
            # -EncodedCommand: pass the script safely (see encode_powershell in safe_run.py).
            [shell, "-NoProfile", "-NonInteractive", "-EncodedCommand",
             encode_powershell(POWERSHELL_SCRIPT)],
            timeout=60,
        )
        basic, disks = parse_windows_json(json.loads(text))
    except (CommandFailed, ReadOnlyViolation, json.JSONDecodeError) as exc:
        warnings.append(f"PowerShell disk query failed: {exc}")

    # Boot mode: Windows API first, then the %firmware_type% variable from PowerShell.
    boot_mode = _firmware_type()
    if boot_mode is None:
        fw = _norm(basic.get("firmware_type"))
        boot_mode = "UEFI" if fw == "uefi" else "Legacy BIOS" if fw == "legacy" else "Unknown"

    # Secure Boot
    sb = _secure_boot_registry()
    if boot_mode == "Legacy BIOS":
        secure_boot = "Off (legacy BIOS has no Secure Boot)"
    elif sb is None:
        secure_boot = "Unknown"
        warnings.append("Secure Boot state not found in the registry.")
    else:
        secure_boot = "On" if sb else "Off"

    is_admin = _is_admin()
    if not disks and not is_admin:
        warnings.append("No disks listed. Try running the terminal as Administrator.")

    return SystemInfo(
        os_name=basic.get("os_name") or f"Windows {platform.release()}",
        os_version=basic.get("os_version") or platform.version(),
        architecture=basic.get("architecture") or platform.machine(),
        boot_mode=boot_mode,
        secure_boot=secure_boot,
        cpu_model=basic.get("cpu_model") or platform.processor() or "Unknown CPU",
        cpu_cores=basic.get("cpu_cores"),
        cpu_threads=basic.get("cpu_threads") or os.cpu_count(),
        ram_bytes=basic.get("ram_bytes"),
        is_admin=is_admin,
        virtual_machine=basic.get("vm"),
        disks=disks,
        warnings=warnings,
    )
