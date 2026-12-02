"""
units.py - Small helpers to turn raw numbers into human-friendly text.
"""

from __future__ import annotations

from typing import Optional


def human_size(num_bytes: Optional[int]) -> str:
    """
    Turn a number of bytes into text like "476.9 GiB".

    We divide by 1024 each step (binary units). That is also what Windows
    Explorer does, although Explorer writes "GB". Disk makers divide by
    1000, which is why a "500 GB" disk shows up as about 465.8 GiB.
    """
    # None means "unknown" -> show a dash in the table.
    if num_bytes is None:
        return "-"
    # Start in bytes and climb the unit ladder while the number is big.
    size = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        # Stop when the number fits under 1024 in this unit.
        if abs(size) < 1024 or unit == "TiB":
            # Bytes have no decimals; bigger units get one decimal.
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"  # not reached, keeps type checkers happy
