"""Local working copies, keyed by UDID."""
from __future__ import annotations

import os
import re
import shutil
import subprocess

from .config import Settings

_MOUNT_LINE = re.compile(r" on (.+) \([^()]*\)$")

PROG = "iphone-gdrive-backup"       # replaced by the launcher's name at startup


def stage_dir(s: Settings, udid: str) -> str:
    return f"{s.staging}/{udid}"


def img_path(s: Settings, udid: str) -> str:
    return f"{s.staging}/{udid}/backup.sparsebundle"


def mnt_path(s: Settings, udid: str) -> str:
    return f"{s.staging}/{udid}/mnt"


def pending_bands(s: Settings, udid: str) -> str:
    """Changed bands of a streamed backup, waiting to be uploaded."""
    return f"{s.staging}/{udid}/pending-bands"


def pending(s: Settings, udid: str) -> bool:
    return os.path.isfile(os.path.join(stage_dir(s, udid), "pending-upload"))


def mounts_inside(path: str) -> list:
    """Mount points at or below path (a stream mount there is a live view of Drive)."""
    path = os.path.realpath(path).rstrip("/")
    o = subprocess.run(["mount"], stdout=subprocess.PIPE, text=True).stdout
    found = []
    for line in o.splitlines():
        m = _MOUNT_LINE.search(line)
        if m:
            mp = m.group(1)
            for p in {mp, os.path.realpath(mp)}:
                if p == path or p.startswith(path + "/"):
                    found.append(mp)
                    break
    return found


def remove_tree(path: str) -> bool:
    """shutil.rmtree, but never into a mounted file system: deleting inside a stream mount would
    delete files on Drive. Returns False (and deletes nothing) if something is still mounted."""
    if not os.path.lexists(path):
        return True
    inside = mounts_inside(path)
    if inside:
        from .log import log
        log(f"ERROR: not deleting {path}: still mounted inside it: {', '.join(inside)}")
        return False
    shutil.rmtree(path, ignore_errors=True)
    return True
