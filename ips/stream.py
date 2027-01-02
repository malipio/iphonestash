"""Streamed runs: the image on Drive is attached through an rclone NFS mount.

Backups: reads fetch only what is needed; writes stay in rclone's local cache (it never uploads on its own:
the write-back delay is years). After the run rclone is stopped, the changed ("dirty") files are
moved out of the cache, and the normal upload sends only those. See docs/design/streaming-spec.md.

`verify`: the mount is read-only, and md5_check() compares the bands with the MD5s Drive stored at upload.
See docs/design/streamed-verify-spec.md.
"""
from __future__ import annotations

import contextlib
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import threading
import time

from . import device, paths, remote
from .config import Settings
from .log import die, human, log
from .run import child_env

STATS_SECS = 5                  # how often a read-only mount logs how much it fetched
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
    """One rclone NFS mount of one bundle on Drive, with a private write-holding cache.
    readonly: nothing can be written, and the cache only holds what was read."""

    def __init__(self, s: Settings, udid: str, folder: str, logfile: str, readonly: bool = False):
        self.s, self.udid, self.folder, self.logfile = s, udid, folder, logfile
        self.mp, self.cache = mount_point(s, udid), cache_dir(s, udid)
        self.readonly = readonly
        self.proc = None
        self.guard = None
        self.before = None              # listing() of the bundle when a check started, for unchanged()
        self._reached = float("-inf")
        self._stopping = threading.Event()

    def start(self) -> None:
        stop_stale(self.s, self.udid)
        shutil.rmtree(self.cache, ignore_errors=True)       # never let rclone see old dirty files
        os.makedirs(self.cache)
        os.makedirs(self.mp, exist_ok=True)
        if self.readonly:       # twice the reserve: evict what was read before the disk guard stops the run
            flags, keep_free = ["--read-only", "--use-json-log", "--stats", f"{STATS_SECS}s",
                                "--stats-log-level", "NOTICE"], 2 * self.s.stream_reserve
        else:
            flags, keep_free = ["--vfs-write-back", WRITE_BACK], self.s.stream_reserve
        cmd = ["rclone", "nfsmount", remote.r_path(self.s, self.folder), self.mp,
               "--vfs-cache-mode", "full", "--cache-dir", self.cache, *flags,
               "--vfs-cache-max-size", f"{self.s.stream_limit}B",
               "--vfs-cache-min-free-space", f"{keep_free}B",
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
        if self.readonly:
            threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        """If rclone ends by itself, macOS blocks everything that reads the mount, forever. Unmounting it turns
        that into errors, and check() then reports the lost connection."""
        while not self._stopping.wait(1):
            if self.proc.poll() is not None:
                log("rclone stopped unexpectedly — unmounting")
                subprocess.run(["umount", "-f", self.mp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return

    def stop(self) -> None:
        """Unmount and end rclone WITHOUT uploading anything. Safe to call more than once."""
        self._stopping.set()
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

    def check(self, error: bool = False, now: bool = False) -> None:
        """Dies if the run can't go on: the disk is full, rclone ended, or (asked after an error, at most once a
        minute unless `now`) Drive can't be reached. Errors then say nothing about the backup."""
        if self.guard:
            if error:
                self.guard.check()
            self.guard.fail_if_tripped()
        if self.proc is None or self.proc.poll() is not None:
            die(f"the connection to Drive was lost: rclone stopped (see {self.logfile}) — not verified")
        if error and (now or time.monotonic() - self._reached > 60):
            if not remote.remote_has(remote.r_path(self.s, self.folder)):       # dies if Drive can't be reached
                die(f"{remote.r_path(self.s, self.folder)} is no longer there — not verified")
            self._reached = time.monotonic()
        if now:
            self.unchanged()

    def unchanged(self) -> None:
        """Dies if the bundle on Drive isn't the one the check started with (a backup from another Mac): a mix of
        old and new bands looks damaged."""
        if self.before is not None and listing(self.s, self.folder) != self.before:
            die("the backup on Drive changed during this check (another Mac, or a manual change?) — not verified. "
                "Verify it again.")

    def fetched_bytes(self) -> int | None:
        """Bytes read from Drive so far by a read-only mount (what was fetched twice counts twice).
        Waits for rclone to log its next count; None if it doesn't."""
        try:
            with open(self.logfile, "rb") as f:
                f.seek(0, os.SEEK_END)
                deadline = time.monotonic() + STATS_SECS + 1
                new = b""
                while time.monotonic() < deadline:
                    new += f.read()
                    found = re.search(rb'"stats":\{"bytes":(\d+)', new)
                    if found:
                        return int(found[1])
                    time.sleep(0.2)
        except OSError:
            pass
        return None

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
    readonly: for a check. No soft limit, because rclone evicts what was only read.
    """

    def __init__(self, s: Settings, cache: str, every: float = 2.0, readonly: bool = False):
        self.s, self.cache, self.every, self.readonly = s, cache, every, readonly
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
        if not self._warned and not self.readonly:
            used = _cache_bytes(self.cache)
            if used > self.s.stream_limit:
                self._warned = True
                log(f"WARNING: this backup already holds {human(used)} locally, over ISTASH_STREAM_LIMIT "
                    f"({human(self.s.stream_limit)}); going on while there is free space")

    def fail_if_tripped(self) -> None:
        if self.tripped and self.readonly:
            die(f"out of disk space in {self.s.staging} — not verified, Google Drive is unchanged. "
                f"Free some space (or set ISTASH_STAGING to another disk) and verify again.")
        if self.tripped:
            die(f"out of disk space in {self.s.staging} — nothing was uploaded, Google Drive is unchanged. "
                f"Free some space (or set ISTASH_STAGING to another disk) and run the backup again.")

    def _run(self):
        while not self._stop.wait(self.every):
            try:
                self.check()
            except OSError:
                pass


def check_space(s: Settings, readonly: bool = False) -> None:
    free = device.free_bytes(s.staging)
    log(f"local space: free {human(free)} (streamed: " + (
        f"a read cache of at most {human(s.stream_limit)})" if readonly else
        f"only changed bands are kept, soft limit {human(s.stream_limit)})"))
    if free < s.stream_reserve and s.force != "1":
        die(f"less than {human(s.stream_reserve)} free in {s.staging} (ISTASH_STREAM_RESERVE) — "
            f"free some space, or set ISTASH_STAGING=<other disk>")
    if free < s.stream_limit and not readonly:
        log(f"WARNING: less than {human(s.stream_limit)} free — a large backup may stop for lack of space "
            f"(Google Drive stays unchanged if it does)")


# ---------------------------------------------------------------- MD5 of every band (verify --depth full)
_MD5 = re.compile(r"[0-9a-f]{32}")


def need_md5(s: Settings) -> None:
    """Dies if the remote doesn't store MD5s. Asked before a long check, not at its end."""
    p = subprocess.run(["rclone", "backend", "features", f"{s.remote}:"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=child_env())
    try:
        hashes = json.loads(p.stdout)["Hashes"] or []
    except (ValueError, KeyError, TypeError):
        return                                          # unknown: md5_check() finds out
    if "md5" not in hashes:
        _no_md5(s)


def _no_md5(s: Settings):
    die(f"the remote '{s.remote}:' stores no MD5 checksums, so the bands can't be compared with them — "
        f"use --depth files, which still checks every file in the backup")


def count_bands(files) -> int:
    """How many of the bundle's files are bands (the others are small: Info.plist, token, …)."""
    return sum(1 for path in files if path.startswith("bands/"))


def parse_md5(line: str) -> tuple:
    """A line of `rclone md5sum` -> (path, MD5 or "")."""
    md5, path = line[:32], line.rstrip("\n")[34:]
    return path, md5 if _MD5.fullmatch(md5) else ""


def compare_md5(stored: dict, read: dict) -> list:
    """Files of the bundle whose contents aren't what Drive recorded at upload: [(path, what is wrong)]."""
    bad = []
    for path in sorted(stored.keys() | read.keys()):
        if not stored.get(path):
            bad.append((path, "Drive has no MD5 for it"))
        elif not read.get(path):
            bad.append((path, "missing, or could not be read"))
        elif read[path] != stored[path]:
            bad.append((path, "differs from the MD5 that Drive recorded at upload"))
    return bad


def _md5sum(s: Settings, folder: str, logfile: str, *flags, each=None, only=None) -> tuple:
    """(exit code, {path: MD5}) of `rclone md5sum` on the bundle; each(path) is called as they come in.
    only: just these files."""
    found = {}
    if only is not None:
        flags = (*flags, "--files-from-raw", "-")
    with open(logfile, "ab") as err:
        p = subprocess.Popen(["rclone", "md5sum", *flags, "--low-level-retries", "20", remote.r_path(s, folder)],
                             stdin=subprocess.DEVNULL if only is None else subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=err, encoding="utf-8", env=child_env())
        try:
            if only is not None:
                with contextlib.suppress(BrokenPipeError), p.stdin:     # rclone ended: its exit code tells
                    p.stdin.write("".join(f"{path}\n" for path in only))
            for line in p.stdout:
                path, md5 = parse_md5(line)
                found[path] = md5
                if each:
                    each(path)
            return p.wait(), found
        finally:                                        # Ctrl-C or SIGTERM: don't leave it reading Drive
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdout.close()


def md5_check(s: Settings, job, folder: str, sizes: dict, logfile: str) -> list:
    """Read every file of the bundle from Drive, and compare its MD5 with the one Drive stored at upload.
    Nothing is written to the disk. sizes: {path: bytes}, for the progress. Returns compare_md5()."""
    rc, stored = _md5sum(s, folder, logfile)
    if stored and not any(stored.values()):
        _no_md5(s)
    if rc != 0 or not stored:
        die(f"could not get the MD5s stored on Drive (rclone exit {rc}, see {logfile}) — bands not checked")
    done, count, total = 0, 0, sum(sizes.values())

    def each(path):
        nonlocal done, count
        done += sizes.get(path, 0)
        count += count_bands([path])
    bands = count_bands(stored)
    rc, read = job.progress(lambda: f"{count:,} of {bands:,} bands", lambda: _md5sum(
        s, folder, logfile, "--download", each=each), total=total, measure=lambda: done)
    lost = [path for path in stored if not read.get(path)]
    if rc != 0 and lost:                                # maybe the connection was only gone for a while
        remote.remote_has(remote.r_path(s, folder))     # dies if it still is
        log(f"      {len(lost):,} files of the image could not be read — reading them again")
        rc, again = job.progress("reading them again", lambda: _md5sum(
            s, folder, logfile, "--download", only=lost))
        read.update(again)
    bad = compare_md5(stored, read)
    if rc != 0 or bad:
        remote.remote_has(remote.r_path(s, folder))     # dies if Drive can't be reached: not a damaged band
    if rc != 0 and not bad:
        die(f"rclone could not read every band (exit {rc}, see {logfile}) — not verified")
    return bad
