"""Logging to stderr ("HH:MM:SS  message"), fatal errors and number formatting."""
from __future__ import annotations

import sys
import threading
import time
from typing import NoReturn

_lock = threading.Lock()


class Fatal(Exception):
    """A fatal error that has already been logged as "ERROR: …"."""


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')}  {msg}\n"
    with _lock:
        sys.stderr.write(line)
        sys.stderr.flush()


def die(msg: str) -> NoReturn:
    log(f"ERROR: {msg}")
    raise Fatal(msg)


def human(n: float) -> str:
    """Bytes -> "12.3 GB"."""
    units = ("B", "KB", "MB", "GB", "TB")
    i = 0
    n = float(n)
    while n >= 1024 and i < len(units) - 1:
        n /= 1024
        i += 1
    return f"{n:.1f} {units[i]}"


def duration(s: int) -> str:
    """Seconds -> "45s", "3m 05s", "1h 02m"."""
    s = int(s)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


class Tee:
    """A minimal text stream writing to several streams (used for checker output)."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, s: str) -> int:
        for st in self.streams:
            st.write(s)
        return len(s)

    def flush(self) -> None:
        for st in self.streams:
            st.flush()
