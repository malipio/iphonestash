"""Run statistics and file history (docs/design/compact-spec.md, section 3).

Totals: one line per run in <log_dir>/stats.jsonl, plain text on this Mac.
History: which files a run added, replaced or deleted, inside the encrypted image only. File IDs aren't
anonymous, so they never go into a log, an error message or stats.jsonl.

Nothing here may fail a backup: errors are logged (without paths, which contain file IDs) and the run goes on.
"""
from __future__ import annotations

import contextlib
import ctypes
import fcntl
import gzip
import json
import os
import re
import stat
import time

from . import __version__, device, image, paths
from .config import Settings
from .log import human, log

HISTORY_DIR = ".iphonestash/history"        # at the top of the volume, next to the <UDID> folder
HISTORY_FORMAT = 1

_BAND = re.compile(r"^bands/([0-9a-f]+)$")
_HASHED = re.compile(r"^([0-9a-f]{2})/(\1[0-9a-f]{38})$")

# <sys/resource.h>
_IOPOL_TYPE_VFS_ATIME_UPDATES, _IOPOL_SCOPE_THREAD, _IOPOL_ATIME_UPDATES_OFF = 2, 1, 1


@contextlib.contextmanager
def _no_atime():
    """Reading a folder updates its access time, and for 257 folders that rewrites bands of the file
    system's catalog. Turn that off for this thread while listing (best effort)."""
    old = -1
    try:
        libc = ctypes.CDLL(None)
        old = libc.getiopolicy_np(_IOPOL_TYPE_VFS_ATIME_UPDATES, _IOPOL_SCOPE_THREAD)
        libc.setiopolicy_np(_IOPOL_TYPE_VFS_ATIME_UPDATES, _IOPOL_SCOPE_THREAD, _IOPOL_ATIME_UPDATES_OFF)
    except (OSError, AttributeError):
        pass
    try:
        yield
    finally:
        if old >= 0:
            libc.setiopolicy_np(_IOPOL_TYPE_VFS_ATIME_UPDATES, _IOPOL_SCOPE_THREAD, old)


def list_files(root: str) -> dict:
    """Every file under root: {relative path: (size, inode, mtime_ns)}; {} if there is no such folder."""
    found = {}
    try:
        os.stat(root)               # not isdir(): an I/O error must not look like an empty backup
    except FileNotFoundError:
        return found
    todo = [""]
    with _no_atime():
        while todo:
            rel = todo.pop()
            with os.scandir(os.path.join(root, rel)) as entries:
                for e in entries:
                    path = f"{rel}/{e.name}" if rel else e.name
                    st = e.stat(follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        todo.append(path)
                    else:
                        found[path] = (st.st_size, st.st_ino, st.st_mtime_ns)
    return found


def file_id(path: str) -> str:
    """A backed-up file's name (the hash of its domain and path); other files, such as Manifest.db, by path."""
    m = _HASHED.match(path)
    return m.group(2) if m else path


def compare(old: dict, new: dict) -> list:
    """The files that are new, replaced or deleted: [{"id", "old", "new"}], sizes in bytes, None = no such file.
    A replaced file has another inode even when its size is the same; one rewritten in place, another mtime."""
    return [{"id": file_id(p), "old": old[p][0] if p in old else None, "new": new[p][0] if p in new else None}
            for p in sorted(old.keys() | new.keys()) if old.get(p) != new.get(p)]


def band_numbers(files) -> list:
    """Band numbers (decimal) of the band files among the bundle's files."""
    return sorted(int(m.group(1), 16) for m in map(_BAND.match, files) if m)


def _reason(e: Exception) -> str:
    """What went wrong, without str(e): it may name a file of the backup."""
    text = getattr(e, "strerror", None)
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


def _append_line(path: str, text: str) -> None:
    """Append the whole line or nothing: a partial one would also spoil the line of the next run."""
    data = (text + "\n").encode()
    with open(path, "ab", buffering=0) as f:
        fcntl.flock(f, fcntl.LOCK_EX)                       # backups of two iPhones can run at once
        size = os.fstat(f.fileno()).st_size
        try:
            while data:
                data = data[f.write(data):]
        except BaseException:
            os.ftruncate(f.fileno(), size)
            raise


class RunStats:
    """Collects the numbers of one run. No method raises an Exception."""

    def __init__(self, s: Settings, udid: str, kind: str):
        self.s, self.udid, self.kind = s, udid, kind    # kind: "stream", "download", "first" or "import"
        self.t0, self.start = time.time(), time.monotonic()
        self.old = {}               # files before the run; None = could not be listed
        self.bundle = {}            # local image before the run; None = could not be listed
        self.band_bytes = self.files = self.bytes = self.used = None

    def _try(self, what: str, fn, *args):
        try:
            return fn(*args)
        except Exception as e:  # noqa: BLE001 — statistics never fail a backup
            log(f"WARNING: could not {what} ({_reason(e)}) — the backup goes on")
            return None

    def _list(self, job, mnt: str):
        """The backup folder's files, with how long it took and what it fetched from Drive."""
        folder = f"{mnt}/{self.udid}"
        cached = job.stream.cached_bytes if job.stream else None
        before = cached() if cached else 0
        start = time.monotonic()
        files = job.progress("listing the files of the backup", list_files, folder)
        secs = time.monotonic() - start
        fetched = f", about {human(max(0, cached() - before))} fetched" if cached else ""
        log(f"      listed {len(files)} files of the backup in {secs:.1f}s{fetched}")
        return files

    # ------------------------------------------------------------ steps of a run, in this order
    def before_attach(self, img: str) -> None:
        """A downloaded image: remember its bands, to tell later which ones the run changed."""
        self.bundle = self._try("list the image's bands", list_files, img)

    def attached(self, job, img: str, mnt: str) -> None:
        """The image is attached and the backup hasn't started."""
        self.band_bytes = self._try("read the band size", image.band_bytes, img)
        if self.kind in ("stream", "download"):
            self.old = self._try("list the files of the backup", self._list, job, mnt)

    def backed_up(self, job, mnt: str) -> None:
        """The backup succeeded and the image is still attached: compare, and write the history into the image."""
        new = self._try("list the files of the backup", self._list, job, mnt)
        if new is not None and self.old is not None:
            changes = compare(self.old, new)
            received = [c["new"] for c in changes if c["new"] is not None]
            self.files, self.bytes = len(received), sum(received)
            if self.kind != "import":                       # an import starts an empty history
                self._try("write the file history", self._write_history, mnt, changes)
        self.used = self._try("read the space used", device.used_bytes, mnt)

    def _write_history(self, mnt: str, changes: list) -> None:
        head = {"format": HISTORY_FORMAT, "version": __version__, "kind": self.kind, "band_bytes": self.band_bytes}
        data = gzip.compress("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in [head, *changes]).encode())
        folder = f"{mnt}/{HISTORY_DIR}"
        os.makedirs(folder, exist_ok=True)
        path = f"{folder}/{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(self.t0))}.jsonl.gz"
        with open(path, "xb") as f:
            try:
                f.write(data)
                f.flush()
            except OSError:
                os.remove(path)                             # no half-written history
                raise

    def save_streamed(self, before: list, bands: str) -> None:
        """before: stream.listing() of the bundle on Drive; bands: folder with the changed files."""
        def totals():
            old = {path: size for path, size, _ in before}
            changed = {path: v[0] for path, v in list_files(bands).items()}
            self._append(old, changed, sum({**old, **changed}.values()))
        self._try("write the run statistics", totals)

    def save_local(self) -> None:
        """The same for a whole local image, detached and ready to upload."""
        def totals():
            now = list_files(paths.img_path(self.s, self.udid))
            changed = None
            if self.bundle is not None:
                changed = {p: v[0] for p, v in now.items() if self.bundle.get(p) != v}
            self._append(self.bundle, changed, sum(v[0] for v in now.values()))
        self._try("write the run statistics", totals)

    def _append(self, old, changed, image_bytes: int) -> None:
        """One line in stats.jsonl. changed: {path: size} of the bundle's files to upload, None = unknown."""
        known = changed is not None
        line = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.t0)), "version": __version__,
            "udid": self.udid, "kind": self.kind, "duration_secs": round(time.monotonic() - self.start),
            "files_received": self.files, "bytes_received": self.bytes, "band_bytes": self.band_bytes,
            "bands_new": band_numbers(p for p in changed if p not in old) if known else None,
            "bands_rewritten": band_numbers(p for p in changed if p in old) if known else None,
            "gaps_reserved": 0,                             # until gap reservation exists (spec, section 2)
            "upload_bytes": sum(changed.values()) if known else None,
            "image_bytes": image_bytes, "used_bytes": self.used,
        }
        os.makedirs(self.s.log_dir, exist_ok=True)
        _append_line(os.path.join(self.s.log_dir, "stats.jsonl"), json.dumps(line))
