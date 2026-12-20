"""Readable backup folder names on Drive: "<device name> (<model>) [<UDID>].sparsebundle".

Older "<UDID>.sparsebundle" folders are still recognised.
"""
from __future__ import annotations

import functools
import plistlib
import re

MODELS_PLIST = ("/System/Library/CoreServices/CoreTypes.bundle/Contents/Library/"
                "MobileDevices.bundle/Contents/Info.plist")

_DROP = re.compile(r"[/:\\\[\]]")
_SPACE = re.compile(r"[ \t\n\v\f\r\x00-\x1f\x7f]+")
_WS = " \t\n\v\f\r"
_UDID_LABEL = re.compile(r"\[([A-Za-z0-9-]+)\]\.sparsebundle$")
_UDID_ONLY = re.compile(r"^([A-Za-z0-9-]+)\.sparsebundle$")


@functools.lru_cache(maxsize=None)
def _models(path: str = MODELS_PLIST) -> dict:
    try:
        with open(path, "rb") as f:
            data = plistlib.load(f)
    except Exception:  # noqa: BLE001 — missing or unreadable: fall back to the code
        return {}
    out = {}
    for t in data.get("UTExportedTypeDeclarations", []):
        codes = t.get("UTTypeTagSpecification", {}).get("com.apple.device-model-code", [])
        for c in [codes] if isinstance(codes, str) else codes:
            out.setdefault(c, t.get("UTTypeDescription", ""))
    return out


def model_name(product_type: str) -> str:
    """ProductType -> marketing name (iPhone16,1 -> iPhone 15 Pro); unknown -> the code."""
    if not product_type:
        return product_type or ""
    return _models().get(product_type) or product_type


def clean_label(s: str) -> str:
    """Make a device name safe for a folder name."""
    s = _SPACE.sub(" ", _DROP.sub("", s or "")).strip(_WS)
    return s[:60]


def remote_label(name: str, product_type: str, udid: str) -> str:
    n = clean_label(name)
    m = clean_label(model_name(product_type))
    return f"{n or 'iPhone'} ({m or 'unknown model'}) [{udid}].sparsebundle"


def udid_of_folder(folder: str) -> str:
    """Folder name -> UDID ("" if it is not one of ours)."""
    m = _UDID_LABEL.search(folder) or _UDID_ONLY.match(folder)
    return m.group(1) if m else ""


def display_name(folder: str) -> str:
    """Folder name -> "iPhone Alex (iPhone 15 Pro)"."""
    s = folder[:-len(".sparsebundle")] if folder.endswith(".sparsebundle") else folder
    i = s.rfind(" [")
    if i >= 0 and s.endswith("]"):
        s = s[:i]
    return s
