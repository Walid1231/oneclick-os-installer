"""
report.py - Turn a SystemInfo into rows of text, and print them as tables.

The row-building functions (system_rows, disk_rows, partition_rows) are
shared: the terminal report below uses them, and so does the program
window (oneclick/gui/detect_page.py). That way both always show exactly
the same information.

We draw terminal tables with plain ASCII characters (+ - |) because some
Windows terminals cannot show fancy box-drawing characters.
"""

from __future__ import annotations

from ..utils.units import human_size
from .models import DiskInfo, SystemInfo

# Column titles, shared by the terminal report and the program window.
SYSTEM_HEADERS = ["Item", "Value"]
DISK_HEADERS = ["Disk", "Model", "Size", "Type", "Bus", "Table", "Unallocated", "Notes"]
PARTITION_HEADERS = ["Partition", "Size", "Filesystem", "Free", "Mounted at", "Role", "Label"]

# Text shown next to the disk that holds the running operating system.
SYSTEM_DISK_NOTE = "RUNNING OS IS HERE"


def _text(value) -> str:
    """Show None as '-', everything else as text."""
    return "-" if value in (None, "") else str(value)


# ===========================================================================
# Row builders (used by both the terminal and the window)
# ===========================================================================

def system_rows(info: SystemInfo) -> list[list[str]]:
    """Rows for the SYSTEM table: [item name, value]."""
    cpu = info.cpu_model
    if info.cpu_cores or info.cpu_threads:
        cpu += f"  ({_text(info.cpu_cores)} cores / {_text(info.cpu_threads)} threads)"
    return [
        ["Operating system", info.os_name],
        ["Version", info.os_version],
        ["Architecture", info.architecture],
        ["Boot mode", info.boot_mode],
        ["Secure Boot", info.secure_boot],
        ["CPU", cpu],
        ["RAM", human_size(info.ram_bytes)],
        ["Running as admin/root", "Yes" if info.is_admin else "No"],
        ["Virtual machine", info.virtual_machine or "No (looks like real hardware)"],
    ]


def disk_rows(info: SystemInfo) -> list[list[str]]:
    """Rows for the DISKS table, one row per disk, in the same order as info.disks."""
    rows = []
    for d in info.disks:
        notes = []
        if d.is_system_disk:
            notes.append(SYSTEM_DISK_NOTE)   # the disk we must protect most
        if d.is_removable:
            notes.append("removable")
        rows.append([
            d.name,
            _text(d.model),
            human_size(d.size_bytes),
            d.disk_type,
            _text(d.bus),
            d.partition_table,
            human_size(d.unallocated_bytes),
            ", ".join(notes) or "-",
        ])
    return rows


def partition_rows(disk: DiskInfo) -> list[list[str]]:
    """Rows for the PARTITIONS table of one disk."""
    return [[
        p.name,
        human_size(p.size_bytes),
        _text(p.filesystem),
        human_size(p.free_bytes),
        _text(p.mount_point),
        _text(p.role),
        _text(p.label),
    ] for p in disk.partitions]


# ===========================================================================
# Terminal output
# ===========================================================================

def format_table(headers: list[str], rows: list[list[str]]) -> str:
    """
    Build a text table.

    headers - the column titles, e.g. ["Disk", "Size"]
    rows    - a list of rows; each row is a list of cell texts
    """
    # Width of each column = the longest text in that column (title or cell).
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    # A border line like +------+-----+
    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def line(cells: list[str]) -> str:
        # One row like | text | text |, each cell padded to its column width.
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    out = [border, line(headers), border]       # top border, titles, border under titles
    out += [line(r) for r in rows]              # every data row
    out.append(border)                          # bottom border
    return "\n".join(out)


def render_report(info: SystemInfo) -> str:
    """Build the full multi-section report as one string."""
    parts: list[str] = []
    parts.append("=" * 72)
    parts.append(" OneClick OS Installer - System Detector   (READ-ONLY: nothing is changed)")
    parts.append("=" * 72)

    # Section 1: the computer
    parts.append("\nSYSTEM")
    parts.append(format_table(SYSTEM_HEADERS, system_rows(info)))

    # Section 2: disks overview
    parts.append("\nDISKS")
    rows = disk_rows(info)
    if rows:
        parts.append(format_table(DISK_HEADERS, rows))
    else:
        parts.append("  (no disks found - see warnings below)")

    # Section 3: partitions of each disk
    for d in info.disks:
        parts.append(f"\nPARTITIONS ON {d.name}  ({d.partition_table}, {human_size(d.size_bytes)})")
        if not d.partitions:
            parts.append("  (no partitions - empty disk)")
            continue
        parts.append(format_table(PARTITION_HEADERS, partition_rows(d)))

    # Section 4: warnings
    if info.warnings:
        parts.append("\nWARNINGS")
        parts += [f"  ! {w}" for w in info.warnings]

    parts.append("\nSizes use binary units: 1 GiB = 1024 MiB (Windows shows the same number as 'GB').")
    return "\n".join(parts)
