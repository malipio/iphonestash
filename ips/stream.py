"""Streamed backups: the image on Drive is attached through an rclone NFS mount.

Reads fetch only what is needed; writes stay in rclone's local cache (it never uploads on its own:
the write-back delay is years). After the run rclone is stopped, the changed ("dirty") files are
moved out of the cache, and the normal upload sends only those. See docs/design/streaming-spec.md.
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import signal
import subprocess
import threading
import time

from . import device, paths, remote
from .config import Settings
from .log import die, human, log
from .run import child_env

WRITE_BACK = "87600h"           # ten years: rclone must never upload by itself
SKIP = (".DS_Store",)           # plus AppleDouble "._*" files that macOS writes on NFS mounts


def mount_point(s: Settings, udid: str) -> str:
    return f"{paths.stage_dir(s, udid)}/stream.sparsebundle"


def cache_dir(s: Settings, udid: str) -> str:
    return f"{paths.stage_dir(s, udid)}/stream-cache"


def pid_file(s: Settings, udid: str) -> str:
    return f"{paths.stage_dir(s, udid)}/stream.pid"


def is_mounted(path: str) -> bool:
    o = subprocess.run(["mount"], stdout=subprocess.PIPE, text=True).stdout
    return f" on {path} (" in o


def listing(s: Settings, folder: str) -> list:
    """Every file of the bundle on Drive: (path, size, modtime). Unreachable Drive is fatal."""
    p = subprocess.run(["rclone", "lsjson", "-R", "--files-only", remote.r_path(s, folder)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, env=child_env())
    if p.returncode != 0:
        die(f"cannot list {remote.r_path(s, folder)} (rclone exit {p.returncode}): {p.stderr.strip()}")
    return sorted((e["Path"], e["Size"], e["ModTime"]) for e in json.loads(p.stdout or "[]"))


def skipped(name: str) -> bool:
    return name.startswith("._") or name in SKIP


def dirty_files(meta_root: str) -> list:
    """Changed files under an rclone VFS metadata folder: [(relative path, size, complete)].
    complete = the cache holds the whole file (needed to upload it ourselves)."""
    found = []
    for root, dirs, files in os.walk(meta_root):
        dirs[:] = [d for d in dirs if not skipped(d)]
        for f in files:
            if skipped(f):
                continue
            with open(os.path.join(root, f), encoding="utf-8") as fh:
                m = json.load(fh)
            if not m.get("Dirty"):
                continue
            size, rs = m.get("Size", 0), m.get("Rs") or []
            complete = size == 0 or (len(rs) == 1 and rs[0]["Pos"] == 0 and rs[0]["Size"] >= size)
            found.append((os.path.relpath(os.path.join(root, f), meta_root), size, complete))
    return sorted(found)


def find_root(base: str, folder: str) -> str:
    """The cache folder that mirrors the bundle (rclone names it after the remote and its path)."""
    hits = [os.path.join(r, d) for r, ds, _ in os.walk(base) for d in ds if d == folder]
    if len(hits) != 1:
        die(f"cannot find the bundle '{folder}' in rclone's cache ({len(hits)} matches) — nothing uploaded")
    return hits[0]


def _cache_bytes(path: str) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_blocks * 512
            except OSError:
                pass
    return total


def _images_from(path: str) -> list:
    """Devices of disk images attached from path (the bundle itself is the mount point) or below it."""
    paths_ = {path.rstrip("/"), os.path.realpath(path).rstrip("/")}
    p = subprocess.run(["hdiutil", "info", "-plist"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        info = plistlib.loads(p.stdout)
    except Exception:  # noqa: BLE001
        return []
    devs = []
    for img in info.get("images", []):
        ip = str(img.get("image-path", "")).rstrip("/")
        if any(ip == p or ip.startswith(p + "/") for p in paths_):
            ents = [e.get("dev-entry", "") for e in img.get("system-entities", [])]
            whole = min((d for d in ents if d), key=len, default="")
            if whole:
                devs.append(whole)
    return devs


def stop_stale(s: Settings, udid: str) -> None:
    """Remove what a crashed earlier run left: images attached from the mount, the mount, rclone."""
    mp = mount_point(s, udid)
    for dev in _images_from(mp):
        subprocess.run(["hdiutil", "detach", "-force", dev], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if is_mounted(mp):
        log("removing a stream mount left by an earlier run")
        subprocess.run(["umount", "-f", mp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with open(pid_file(s, udid)) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return
    cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], stdout=subprocess.PIPE, text=True).stdout
    if "rclone" in cmd and "nfsmount" in cmd and mp in cmd:
        log(f"stopping rclone left by an earlier run (pid {pid}) — nothing of it is uploaded")
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.remove(pid_file(s, udid))
    except OSError:
        pass


class Stream:
    """One rclone NFS mount of one bundle on Drive, with a private write-holding cache."""

    def __init__(self, s: Settings, udid: str, folder: str, logfile: str):
        self.s, self.udid, self.folder, self.logfile = s, udid, folder, logfile
        self.mp, self.cache = mount_point(s, udid), cache_dir(s, udid)
        self.proc = None
        self.guard = None

    def start(self) -> None:
        stop_stale(self.s, self.udid)
        shutil.rmtree(self.cache, ignore_errors=True)       # never let rclone see old dirty files
        os.makedirs(self.cache)
        os.makedirs(self.mp, exist_ok=True)
        cmd = ["rclone", "nfsmount", remote.r_path(self.s, self.folder), self.mp,
               "--vfs-cache-mode", "full", "--cache-dir", self.cache, "--vfs-write-back", WRITE_BACK,
               "--vfs-cache-max-size", f"{self.s.stream_limit}B",
               "--vfs-cache-min-free-space", f"{self.s.stream_reserve}B",
               "--vfs-cache-poll-interval", "10s", "-o", "locallocks", "--log-file", self.logfile]
        # own session: Ctrl-C reaches only us, and we stop rclone in the right order
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, env=child_env(), start_new_session=True)
        with open(pid_file(self.s, self.udid), "w") as f:
            f.write(f"{self.proc.pid}\n")
        deadline = time.monotonic() + 60
        while not is_mounted(self.mp):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                self.stop()
                die(f"could not mount {remote.r_path(self.s, self.folder)} (see {self.logfile})")
            time.sleep(0.2)

    def stop(self) -> None:
        """Unmount and end rclone WITHOUT uploading anything. Safe to call more than once."""
        if self.guard:
            self.guard.stop()
        for dev in _images_from(self.mp):
            subprocess.run(["hdiutil", "detach", "-force", dev], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        if is_mounted(self.mp):
            for extra in ([], ["-f"]):
                if subprocess.run(["umount", *extra, self.mp], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL).returncode == 0:
                    break
                time.sleep(2)
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        try:
            os.remove(pid_file(self.s, self.udid))
        except OSError:
            pass

    def cached_bytes(self) -> int:
        """Local disk space used by the cache (what was fetched plus what was written)."""
        return _cache_bytes(self.cache)

    def collect(self, dest: str) -> tuple:
        """Move the changed files out of the stopped cache into dest. Returns (count, bytes)."""
        if self.proc and self.proc.poll() is None:
            die("internal error: collecting while rclone still runs")
        meta = find_root(os.path.join(self.cache, "vfsMeta"), self.folder)
        data = os.path.join(self.cache, "vfs", os.path.relpath(meta, os.path.join(self.cache, "vfsMeta")))
        files = dirty_files(meta)
        bad = [p for p, _, complete in files if not complete]
        if bad:
            die(f"changed file(s) not fully in the cache: {', '.join(bad[:5])} — nothing uploaded")
        shutil.rmtree(dest, ignore_errors=True)
        total = 0
        for rel, size, _ in files:
            src, dst = os.path.join(data, rel), os.path.join(dest, rel)
            if os.path.getsize(src) != size:
                die(f"{rel}: cached size {os.path.getsize(src)} differs from {size} — nothing uploaded")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(src, dst)
            total += size
        shutil.rmtree(self.cache, ignore_errors=True)
        return len(files), total


class DiskGuard:
    """Watches free space while a streamed run writes into the cache.

    Above the soft limit: one warning. Free space below the reserve: `tripped`, and the running
    backup process (if any) is stopped, so the run fails cleanly before the disk is full.
    """

    def __init__(self, s: Settings, cache: str, every: float = 2.0):
        self.s, self.cache, self.every = s, cache, every
        self.tripped = False
        self.proc = None                # the process to stop when the reserve is reached
        self._warned = False
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._t.start()
        return self

    def stop(self):
        self._stop.set()
        if self._t.is_alive() and self._t is not threading.current_thread():
            self._t.join(timeout=5)

    def check(self) -> None:
        free = device.free_bytes(self.cache)
        if free < self.s.stream_reserve and not self.tripped:
            self.tripped = True
            log(f"free disk space is down to {human(free)} (reserve {human(self.s.stream_reserve)}) — stopping")
            p = self.proc
            if p is not None and p.poll() is None:
                p.terminate()
        if not self._warned:
            used = _cache_bytes(self.cache)
            if used > self.s.stream_limit:
                self._warned = True
                log(f"WARNING: this backup already holds {human(used)} locally, over ISTASH_STREAM_LIMIT "
                    f"({human(self.s.stream_limit)}); going on while there is free space")

    def fail_if_tripped(self) -> None:
        if self.tripped:
            die(f"out of disk space in {self.s.staging} — nothing was uploaded, Google Drive is unchanged. "
                f"Free some space (or set ISTASH_STAGING to another disk) and run the backup again.")

    def _run(self):
        while not self._stop.wait(self.every):
            try:
                self.check()
            except OSError:
                pass


def check_space(s: Settings) -> None:
    free = device.free_bytes(s.staging)
    log(f"local space: free {human(free)} (streamed: only changed bands are kept, "
        f"soft limit {human(s.stream_limit)})")
    if free < s.stream_reserve and s.force != "1":
        die(f"less than {human(s.stream_reserve)} free in {s.staging} (ISTASH_STREAM_RESERVE) — "
            f"free some space, or set ISTASH_STAGING=<other disk>")
    if free < s.stream_limit:
        log(f"WARNING: less than {human(s.stream_limit)} free — a large backup may stop for lack of space "
            f"(Google Drive stays unchanged if it does)")
