"""
progress.py - Progress reporting that works for BOTH the terminal and the GUI.

The download code never prints anything itself. Instead it calls a
"callback" function you give it, passing a Progress object:

    def show(p: Progress):
        print(p.percent, p.speed_bps, p.eta_seconds)

    manager = IsoManager(progress=show)

The terminal passes a function that draws a text bar (render_text_bar);
later the GUI will pass a function that moves a QProgressBar. Same code.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional

from ..utils.units import human_size


@dataclass
class Progress:
    """One progress update."""

    phase: str                         # "download", "verify" (hashing) or "info" (a message)
    done_bytes: int = 0                # bytes finished so far
    total_bytes: Optional[int] = None  # total bytes, if known
    speed_bps: float = 0.0             # current speed in bytes per second
    eta_seconds: Optional[float] = None  # estimated seconds left, if known
    message: str = ""                  # text for "info" updates

    @property
    def percent(self) -> Optional[float]:
        """0-100, or None if the total size is unknown."""
        if not self.total_bytes:
            return None
        return min(100.0, 100.0 * self.done_bytes / self.total_bytes)


# Type name for "a function that takes a Progress and returns nothing".
ProgressCallback = Callable[[Progress], None]


class ProgressTracker:
    """
    Turns "I now have N bytes" into speed and ETA, and calls the callback.

    It only calls the callback about 5 times per second (min_interval),
    because redrawing the screen for every 1 MiB chunk would slow things down.
    """

    WINDOW_SECONDS = 5.0   # speed = average over the last 5 seconds (smooth, but responsive)

    def __init__(self, callback: Optional[ProgressCallback], phase: str,
                 total: Optional[int], start_bytes: int = 0, min_interval: float = 0.2) -> None:
        self.callback = callback
        self.phase = phase
        self.total = total
        self.min_interval = min_interval
        self.last_emit = 0.0
        self.last_done = -1     # last byte count sent to the callback
        # Recent (time, bytes) samples used to compute the speed.
        self.samples: deque[tuple[float, int]] = deque([(time.monotonic(), start_bytes)])

    def update(self, done: int, force: bool = False) -> None:
        """Report that `done` bytes are finished. force=True always reports (e.g. at 100%)."""
        if self.callback is None:
            return
        now = time.monotonic()
        self.samples.append((now, done))
        # Forget samples older than the window (but always keep two).
        while len(self.samples) > 2 and now - self.samples[0][0] > self.WINDOW_SECONDS:
            self.samples.popleft()
        if not force and now - self.last_emit < self.min_interval:
            return
        if force and done == self.last_done:
            return              # this exact number was already reported (avoid a double 100% line)
        self.last_emit = now
        self.last_done = done

        t0, b0 = self.samples[0]
        elapsed = now - t0
        speed = (done - b0) / elapsed if elapsed > 0 else 0.0
        eta = None
        if self.total and speed > 0:
            eta = max(0.0, (self.total - done) / speed)
        self.callback(Progress(self.phase, done, self.total, speed, eta))


def info(callback: Optional[ProgressCallback], message: str) -> None:
    """Send a plain text message ("Fetching checksum list...") through the callback."""
    if callback is not None:
        callback(Progress("info", message=message))


def format_eta(seconds: Optional[float]) -> str:
    """90 -> '1m 30s'; None -> '--'."""
    if seconds is None:
        return "--"
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}h {seconds % 3600 // 60}m"
    if seconds >= 60:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds}s"


def render_text_bar(p: Progress, width: int = 30) -> str:
    """Build one terminal line like: [#########.........]  31.0%  12.4 MiB/s  ETA 2m 5s"""
    label = "Downloading" if p.phase == "download" else "Checking SHA-256"
    if p.percent is None:
        return f"{label}: {human_size(p.done_bytes)}  {human_size(int(p.speed_bps))}/s"
    filled = int(width * p.percent / 100)
    bar = "#" * filled + "." * (width - filled)
    return (f"{label} [{bar}] {p.percent:5.1f}%  "
            f"{human_size(p.done_bytes)} / {human_size(p.total_bytes)}  "
            f"{human_size(int(p.speed_bps))}/s  ETA {format_eta(p.eta_seconds)}")
