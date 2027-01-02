"""Encrypted sparse-bundle images: passphrase, create, attach, detach, compact, fsck."""
from __future__ import annotations

import os
import plistlib
import subprocess
import time

from . import paths
from .config import KC_ACCOUNT, KC_SERVICE, Settings
from .log import die, log
from .run import child_env, hdiutil, run

_PASS = ""


def load_pass(s: Settings) -> str:
    """Image passphrase: ISTASH_PASSPHRASE, else the Keychain (loaded once)."""
    global _PASS
    if _PASS:
        return _PASS
    if s.passphrase_env:
        _PASS = s.passphrase_env
        return _PASS
    p = subprocess.run(["security", "find-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT, "-w"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       text=True, env=child_env())
    if p.returncode != 0:
        die(f"image passphrase not found in the Keychain — run: {paths.PROG} init")
    _PASS = p.stdout.rstrip("\n")
    return _PASS


def is_mounted(mnt: str) -> bool:
    o = subprocess.run(["mount"], stdout=subprocess.PIPE, text=True).stdout
    return f" on {mnt} (" in o


def create(s: Settings, path: str, volname: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    hdiutil(load_pass(s), "create", "-type", "SPARSEBUNDLE", "-fs", "HFS+J", "-size", s.image_size,
            "-volname", volname, "-encryption", "AES-256",
            "-imagekey", f"sparse-band-size={s.band_mb * 2048}", path, capture=True)


def band_bytes(path: str) -> int:
    """Band size of an existing image (ISTASH_BAND_MB only applies to new ones)."""
    with open(os.path.join(path, "Info.plist"), "rb") as f:
        return int(plistlib.load(f)["band-size"])


def attach(s: Settings, path: str, mnt: str, readonly: bool = False) -> None:
    os.makedirs(mnt, exist_ok=True)
    ro = ["-readonly"] if readonly else []
    hdiutil(load_pass(s), "attach", "-nobrowse", "-noautoopen", "-noverify", "-owners", "on", *ro,
            "-mountpoint", mnt, path, capture=True)
    if readonly:
        return
    # keep Spotlight and fseventsd from writing into the image (fewer changed bands to upload)
    try:
        open(os.path.join(mnt, ".metadata_never_index"), "a").close()
    except OSError:
        pass
    try:
        os.makedirs(os.path.join(mnt, ".fseventsd"), exist_ok=True)
        open(os.path.join(mnt, ".fseventsd", "no_log"), "a").close()
    except OSError:
        pass


def detach(mnt: str) -> None:
    if not is_mounted(mnt):
        return
    os.sync()
    for _ in range(5):
        if subprocess.run(["hdiutil", "detach", mnt], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0:
            return
        time.sleep(3)
    log(f"forcing unmount of {mnt}")
    run(["hdiutil", "detach", "-force", mnt], stdout="null")


def on_battery() -> bool:
    """True when the Mac runs on battery: `hdiutil compact` then refuses with "Function not implemented"."""
    p = subprocess.run(["pmset", "-g", "ps"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, text=True, env=child_env())
    return p.returncode == 0 and "'Battery Power'" in p.stdout.split("\n", 1)[0]


def compact(s: Settings, path: str) -> bool:
    """Reclaim space freed inside the image."""
    return hdiutil(load_pass(s), "compact", path, check=False, quiet=True) == 0


def fsck(s: Settings, path: str, logfile: str, job=None, readonly: bool = False) -> bool:
    """File system check of an (unmounted) image: attach without mounting, fsck_hfs read-only."""
    ro = ["-readonly"] if readonly else []
    p = subprocess.run(["hdiutil", "attach", "-stdinpass", "-nomount", "-noverify", "-noautoopen", *ro, path],
                       input=(load_pass(s) + "\0").encode(), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=child_env())
    if p.returncode != 0:
        with open(logfile, "wb") as f:
            f.write(b"the image could not be opened:\n" + p.stderr)
        return False
    lines = p.stdout.decode(errors="replace").splitlines()
    whole = lines[0].split()[0] if lines and lines[0].split() else ""
    dev = next((ln.split()[0] for ln in lines if "Apple_HFS" in ln), "")
    if job is not None:
        job.dev = whole
    ok = True
    try:
        if not dev:
            with open(logfile, "w") as f:
                f.write("no HFS+ volume found in the image\n")
            ok = False
        else:
            with open(logfile, "w") as f:
                rc = subprocess.run(["fsck_hfs", "-fn", dev.replace("disk", "rdisk", 1)],
                                    stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT).returncode
            ok = rc == 0
    finally:
        if whole:
            for extra in ([], ["-force"]):
                if subprocess.run(["hdiutil", "detach", *extra, whole], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL).returncode == 0:
                    break
        if job is not None:
            job.dev = ""
    return ok
