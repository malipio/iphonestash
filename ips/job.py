"""Per-device lock and clean-up, and the progress ticker."""
from __future__ import annotations

import os
import shutil
import signal
import threading
import time

from . import image, paths
from .log import die, duration, human, log


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:                         # someone else's process: alive
        return True
    return True


def take_lock(staging: str, udid: str) -> str:
    """$STAGING/<UDID>.lock/pid — one run per device; a lock left by a crashed run is taken over."""
    d = f"{staging}/{udid}.lock"
    os.makedirs(staging, exist_ok=True)
    try:
        os.mkdir(d)
    except FileExistsError:
        try:
            with open(f"{d}/pid") as f:
                pid = f.read().strip()
        except OSError:
            pid = ""
        if pid.isdigit() and pid_alive(int(pid)):
            die(f"{udid} is busy (another run, pid {pid})")
        shutil.rmtree(d, ignore_errors=True)        # stale lock from a crashed run
        os.mkdir(d)
    with open(f"{d}/pid", "w") as f:
        f.write(f"{os.getpid()}\n")
    return d


class Ticker:
    """Logs a progress line every `every` seconds until stopped.

    With a total and a measure function: "copying: 12.3 GB of 31.0 GB (40%) · 210 MB/s · about
    2m left"; otherwise "compacting… 1m 30s". The label can be a function, for a count in it.
    """

    def __init__(self, label, every: float, total: int = 0, measure=None):
        self.label, self.every, self.total, self.measure = label, every, total, measure
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._t.start()
        return self

    def stop(self):
        self._stop.set()
        if self._t.is_alive():
            self._t.join(timeout=5)

    def _run(self):
        start = time.monotonic()
        while not self._stop.wait(self.every if self.every > 0 else 1):
            el = int(time.monotonic() - start)
            label = self.label() if callable(self.label) else self.label
            if self.measure and self.total > 0:
                try:
                    cur = max(0, int(self.measure()))
                except Exception:  # noqa: BLE001
                    cur = 0
                rate = cur // el if el > 0 else 0
                msg = f"{label}: {human(cur)} of {human(self.total)} ({cur * 100 // self.total}%)"
                if rate > 0:
                    msg += f" · {human(rate)}/s"
                if rate > 0 and cur < self.total:
                    msg += f" · about {duration((self.total - cur) // rate)} left"
            else:
                msg = f"{label}… {duration(el)}"
            log(f"      {msg}")


class Job:
    """What to undo if a command stops early: an attached image, an fsck device, a stream mount
    (stopped without uploading), an unfinished local copy (deleted only on failure and only if no
    upload is pending), the lock."""

    def __init__(self, s):
        self.s = s
        self.mnt = ""
        self.dev = ""
        self.discard = ""
        self.lock = ""
        self.ticker = None
        self.stream = None

    def take_lock(self, udid: str) -> None:
        self.lock = take_lock(self.s.staging, udid)
        # with the lock held, a stream mount or rclone for this device can only be left over from a
        # crashed run: remove it before anything else looks at (or deletes) the staging folder
        from . import stream
        stream.stop_stale(self.s, udid)

    def release_lock(self) -> None:
        if self.lock:
            shutil.rmtree(self.lock, ignore_errors=True)
            self.lock = ""

    def progress(self, label, fn, *args, total: int = 0, measure=None):
        """Run fn(*args) while a ticker prints progress."""
        try:
            every = float(self.s.progress_secs)
        except ValueError:
            every = 60.0
        self.ticker = Ticker(label, every, total, measure).start()
        try:
            return fn(*args)
        finally:
            self.ticker.stop()
            self.ticker = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        failed = exc_type is not None
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)   # finish clean-up even on a 2nd Ctrl-C
        try:
            if self.ticker:
                self.ticker.stop()
            if self.mnt:
                log(f"unmounting {self.mnt}")
                try:
                    image.detach(self.mnt)
                except Exception:  # noqa: BLE001
                    pass
            if self.dev:
                import subprocess
                subprocess.run(["hdiutil", "detach", "-force", self.dev],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if self.stream:
                log("stopping the stream mount (nothing is uploaded)" if failed else "stopping the stream mount")
                try:
                    self.stream.stop()
                except Exception:  # noqa: BLE001
                    pass
                self.stream = None
            if self.discard and failed and not os.path.isfile(f"{self.discard}/pending-upload"):
                if paths.remove_tree(self.discard):
                    log("unfinished local copy deleted — Google Drive is unchanged")
            self.release_lock()
        finally:
            signal.signal(signal.SIGINT, old)
        return False
