"""Local working copies, keyed by UDID."""
from __future__ import annotations

import os

from .config import Settings

PROG = "iphone-gdrive-backup"       # replaced by the launcher's name at startup


def stage_dir(s: Settings, udid: str) -> str:
    return f"{s.staging}/{udid}"


def img_path(s: Settings, udid: str) -> str:
    return f"{s.staging}/{udid}/backup.sparsebundle"


def mnt_path(s: Settings, udid: str) -> str:
    return f"{s.staging}/{udid}/mnt"


def pending(s: Settings, udid: str) -> bool:
    return os.path.isfile(os.path.join(stage_dir(s, udid), "pending-upload"))
