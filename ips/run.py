"""Running external tools (hdiutil, rclone, idevice*, security …)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .log import die

# Secrets are never passed on to child processes.
_SECRET_ENV = ("ISTASH_PASSPHRASE", "BACKUP_PASSWORD")


def child_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in _SECRET_ENV}


def need(cmd: str, pkg: str) -> None:
    if not shutil.which(cmd):
        die(f"'{cmd}' not found — install it with: brew install {pkg}")


def run(cmd, *, input=None, capture=False, check=True, stderr=None, stdout=None, text=True):
    """Run cmd. capture=True returns stdout. check=True dies on a non-zero exit.

    stderr: None = inherit, "null" = discard, "capture" = in the result, "merge" = into stdout.
    """
    kw = {"env": child_env(), "text": text}
    if input is not None:
        kw["input"] = input
    else:
        kw["stdin"] = subprocess.DEVNULL if capture else None
    if capture:
        kw["stdout"] = subprocess.PIPE
    elif stdout == "null":
        kw["stdout"] = subprocess.DEVNULL
    if stderr == "null":
        kw["stderr"] = subprocess.DEVNULL
    elif stderr == "capture":
        kw["stderr"] = subprocess.PIPE
    elif stderr == "merge":
        kw["stderr"] = subprocess.STDOUT
    p = subprocess.run(cmd, **kw)
    if check and p.returncode != 0:
        detail = ""
        if stderr in ("capture",) and p.stderr:
            detail = ": " + p.stderr.strip()
        elif stderr == "merge" and p.stdout:
            detail = ": " + p.stdout.strip()
        die(f"{' '.join(str(c) for c in cmd[:2])} failed (exit {p.returncode}){detail}")
    return p


def out(cmd, **kw) -> str:
    """stdout of cmd (dies if it fails unless check=False)."""
    return run(cmd, capture=True, **kw).stdout


def ok(cmd) -> bool:
    """True if cmd exits 0 (all output discarded)."""
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, env=child_env()).returncode == 0


def hdiutil(passphrase: str, verb: str, *args, capture=False, check=True, quiet=False):
    """hdiutil VERB -stdinpass ARGS, with the image passphrase on stdin (never in argv).

    hdiutil prints "is deprecated" notices on macOS 26+; only those lines are hidden.
    quiet=True discards stdout and stderr entirely (like ">/dev/null 2>&1").
    """
    p = subprocess.run(["hdiutil", verb, "-stdinpass", *args], input=(passphrase + "\0").encode(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=child_env())
    err = p.stderr.decode(errors="replace")
    if not quiet:
        kept = [ln for ln in err.splitlines() if "is deprecated" not in ln]
        if kept:
            sys.stderr.write("\n".join(kept) + "\n")
            sys.stderr.flush()
    if check and p.returncode != 0:
        die(f"hdiutil {verb} failed (exit {p.returncode})")
    return p.stdout.decode(errors="replace") if capture else p.returncode
