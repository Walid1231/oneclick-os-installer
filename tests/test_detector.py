"""
test_detector.py - Automatic checks for Stage 1.

Run from the project folder:
    python -m unittest -v

These tests use SAVED SAMPLE OUTPUT (tests/fixtures/), so they run on any
computer, touch no disks, and also check the Windows code on Linux.
"""

import json
import platform
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from oneclick.detector import render_report
from oneclick.detector.linux import detect_linux, parse_lsblk
from oneclick.detector.models import SystemInfo
from oneclick.detector.windows import POWERSHELL_SCRIPT, parse_windows_json
from oneclick.utils.safe_run import (
    ALLOWED_PROGRAMS,
    ReadOnlyViolation,
    check_powershell_script,
    encode_powershell,
    run_readonly,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text())


class TestLinuxParsing(unittest.TestCase):
    def setUp(self):
        # Pretend every mounted filesystem has 10 GiB free (no real disk needed).
        self.disks = parse_lsblk(load("lsblk_dualboot.json"), free_space_lookup=lambda m: 10 * 1024**3)
        self.by_name = {d.name: d for d in self.disks}

    def test_skips_loop_zram_and_cdrom(self):
        self.assertEqual(sorted(self.by_name), ["/dev/nvme0n1", "/dev/sda"])

    def test_nvme_dual_boot_disk(self):
        nvme = self.by_name["/dev/nvme0n1"]
        self.assertEqual(nvme.disk_type, "NVMe")
        self.assertEqual(nvme.partition_table, "GPT")
        self.assertTrue(nvme.is_system_disk)            # "/" is mounted from it
        self.assertEqual(len(nvme.partitions), 5)
        roles = [p.role for p in nvme.partitions]
        self.assertEqual(roles[0], "EFI System")
        self.assertEqual(roles[3], "Windows Recovery")  # no parttypename -> GUID lookup
        root = nvme.partitions[4]
        self.assertEqual(root.free_bytes, 10 * 1024**3)  # came from free_space_lookup
        self.assertGreater(nvme.unallocated_bytes, 25 * 1024**3)

    def test_usb_stick(self):
        usb = self.by_name["/dev/sda"]
        self.assertEqual(usb.disk_type, "USB")
        self.assertEqual(usb.partition_table, "MBR")
        self.assertTrue(usb.is_removable)
        self.assertFalse(usb.is_system_disk)


class TestWindowsParsing(unittest.TestCase):
    def setUp(self):
        self.basic, self.disks = parse_windows_json(load("windows_sample.json"))

    def test_basic_info(self):
        self.assertEqual(self.basic["os_name"], "Windows 11 Pro")
        self.assertEqual(self.basic["vm"], "VirtualBox")
        self.assertEqual(self.basic["cpu_model"], "AMD Ryzen 5 5600H with Radeon Graphics")

    def test_numeric_enums_are_translated(self):
        d0 = self.disks[0]
        self.assertEqual(d0.partition_table, "GPT")      # "2" -> GPT
        self.assertEqual(d0.bus, "SATA")                 # "11" -> SATA
        self.assertEqual(d0.disk_type, "Virtual")        # VBOX HARDDISK
        self.assertTrue(d0.is_system_disk)

    def test_partitions(self):
        parts = self.disks[0].partitions
        self.assertEqual(parts[0].role, "EFI System")
        self.assertIsNone(parts[0].mount_point)          # "\u0000" = no drive letter
        self.assertEqual(parts[2].mount_point, "C:\\")
        self.assertIn("[Windows is here]", parts[2].role)

    def test_text_enums_usb_and_raw(self):
        usb, hdd = self.disks[1], self.disks[2]
        self.assertEqual((usb.partition_table, usb.disk_type), ("MBR", "USB"))
        self.assertTrue(usb.is_removable)
        self.assertEqual((hdd.partition_table, hdd.disk_type), ("None", "HDD"))
        self.assertEqual(hdd.unallocated_bytes, hdd.size_bytes)


class TestSafety(unittest.TestCase):
    """The detector must be unable to run anything that changes a disk."""

    def test_unknown_programs_are_refused(self):
        for cmd in (["rm", "-rf", "/"], ["dd", "if=/dev/zero", "of=/dev/sda"],
                    ["parted", "/dev/sda", "mklabel", "gpt"], ["diskpart"], ["mkfs.ext4", "/dev/sda1"]):
            with self.assertRaises(ReadOnlyViolation):
                run_readonly(cmd)

    def test_dangerous_powershell_is_refused(self):
        for script in ("Clear-Disk -Number 0 -RemoveData", "Format-Volume -DriveLetter C",
                       "Get-Disk | Initialize-Disk", "Remove-Partition -DiskNumber 0 -PartitionNumber 3",
                       "Set-Partition -DriveLetter C -NewDriveLetter Z"):
            with self.assertRaises(ReadOnlyViolation):
                check_powershell_script(script)
            # ...and hiding it in -EncodedCommand does not help:
            with self.assertRaises(ReadOnlyViolation):
                run_readonly(["powershell", "-EncodedCommand", encode_powershell(script)])

    def test_our_windows_script_passes_the_check(self):
        check_powershell_script(POWERSHELL_SCRIPT)   # must not raise

    def _programs_started_by(self, detect_function):
        """Run a detector for real and record every program it starts."""
        started = []
        real_run = subprocess.run

        def spy(args, *a, **kw):
            started.append(args[0])
            return real_run(args, *a, **kw)

        with mock.patch("subprocess.run", side_effect=spy):
            info = detect_function()
        self.assertIsInstance(info, SystemInfo)
        return info, started

    @unittest.skipUnless(platform.system() == "Linux", "Linux only")
    def test_linux_detector_only_runs_allowed_programs(self):
        _info, started = self._programs_started_by(detect_linux)
        self.assertTrue(all(p in ALLOWED_PROGRAMS for p in started), started)

    @unittest.skipUnless(platform.system() == "Windows", "Windows only")
    def test_windows_detector_real_run(self):
        # Runs the REAL PowerShell query (on GitHub's Windows machine or your PC).
        from oneclick.detector.windows import detect_windows
        info, started = self._programs_started_by(detect_windows)
        self.assertEqual(started, ["powershell"])          # exactly one, allow-listed program
        self.assertGreaterEqual(len(info.disks), 1, info.warnings)
        self.assertIn(info.boot_mode, ("UEFI", "Legacy BIOS"))
        self.assertTrue(any(d.is_system_disk for d in info.disks))


class TestReport(unittest.TestCase):
    def test_report_renders(self):
        basic, disks = parse_windows_json(load("windows_sample.json"))
        info = SystemInfo(os_name=basic["os_name"], os_version=basic["os_version"],
                          architecture="64-bit", boot_mode="UEFI", secure_boot="On",
                          cpu_model=basic["cpu_model"], cpu_cores=4, cpu_threads=4,
                          ram_bytes=basic["ram_bytes"], is_admin=False,
                          virtual_machine=basic["vm"], disks=disks)
        text = render_report(info)
        self.assertIn("RUNNING OS IS HERE", text)
        self.assertIn("PARTITIONS ON Disk 0", text)


if __name__ == "__main__":
    unittest.main()
