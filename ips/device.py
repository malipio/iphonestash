"""iPhone side: connected devices, ideviceinfo queries, local free space."""
from __future__ import annotations

import os
import subprocess

from .config import Settings
from .log import die, human, log
from .run import child_env, need


def need_idevice() -> None:
    for c in ("idevice_id", "ideviceinfo", "idevicebackup2"):
        need(c, "libimobiledevice")


def _ids(flag: str) -> list:
    p = subprocess.run(["idevice_id", flag], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, text=True, env=child_env())
    return [ln for ln in p.stdout.splitlines() if ln.strip()]


def all_devices() -> list:
    seen, out = set(), []
    for u in _ids("-l") + _ids("-n"):
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


# Connection of the device last passed to resolve_conn: [] = USB, ["-n"] = Wi-Fi.
NET: list = []


def resolve_conn(udid: str) -> list:
    """Sets and returns NET for a UDID; dies if the device is not connected."""
    global NET
    if udid in _ids("-l"):
        NET = []
        return NET
    if udid in _ids("-n"):
        NET = ["-n"]
        return NET
    die(f"device {udid} is not connected (USB or Wi-Fi)")


def dinfo(udid: str, net: list, *args):
    """ideviceinfo output (stripped), or None if ideviceinfo failed."""
    p = subprocess.run(["ideviceinfo", "-u", udid, *net, *args], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=child_env())
    return p.stdout.rstrip("\n") if p.returncode == 0 else None


def _int(v) -> int:
    try:
        return int((v or "0").strip())
    except ValueError:
        return 0


def free_bytes(path: str) -> int:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def used_bytes(path: str) -> int:
    st = os.statvfs(path)
    return (st.f_blocks - st.f_bfree) * st.f_frsize


def check_space(s: Settings, udid: str, download_bytes: int) -> None:
    """Enough room in STAGING for the image (download size or data on the phone, +10%, +2 GB)?"""
    net = NET
    cap = _int(dinfo(udid, net, "-q", "com.apple.disk_usage", "-k", "TotalDataCapacity"))
    avail = _int(dinfo(udid, net, "-q", "com.apple.disk_usage", "-k", "TotalDataAvailable"))
    used = cap - avail if cap > avail else 0
    want = max(download_bytes, used) * 11 // 10 + 2 * 1024 ** 3
    free = free_bytes(s.staging)
    log(f"local space: need up to ~{human(want)}, free {human(free)}")
    if free < want and s.force != "1":
        die(f"not enough free space in {s.staging} (set ISTASH_FORCE=1 to try anyway, or "
            f"ISTASH_STAGING=<external disk>)")
