"""Settings: environment variables > config file (ISTASH_*=value lines) > defaults.

The config file holds ISTASH_*=value lines; values may be quoted, and a trailing "# comment" is dropped.
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass

# The tool was called iphone-gdrive-backup until 2026-12-21. Its Keychain item, config file, staging folder
# (locks, pending uploads, stream mounts) and logs keep that name, so existing state needs no migration.
LEGACY_ID = "iphone-gdrive-backup"

KC_SERVICE = LEGACY_ID
KC_ACCOUNT = "image-passphrase"
DEPTHS = ("image", "index", "files", "full")          # how much `verify` checks, each level includes the ones before
NEVER_FROM_FILE = ("ISTASH_PASSPHRASE", "ISTASH_CONFIG")

_LINE = re.compile(r"^[ \t\n\v\f\r]*(ISTASH_[A-Z_]+)[ \t\n\v\f\r]*=[ \t\n\v\f\r]*(.*)$")
_QUOTED = re.compile(r"""^"([^"]*)"|^'([^']*)'""")
_COMMENT = re.compile(r"[ \t\n\v\f\r]#")


def config_path(env=None) -> str:
    env = os.environ if env is None else env
    return env.get("ISTASH_CONFIG") or os.path.expanduser(f"~/.config/{LEGACY_ID}/config")


def parse_config(text: str) -> dict:
    """ISTASH_* values from the config file text (later lines win)."""
    out = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        q = _QUOTED.match(val)
        if q:
            val = q.group(1) if q.group(1) is not None else q.group(2)
        else:
            c = _COMMENT.search(val)
            if c:
                val = val[:c.start()]               # drop a trailing "# comment"
            val = val.rstrip(" \t\n\v\f\r")
        if key in NEVER_FROM_FILE:
            continue
        out[key] = val
    return out


def merged_values(env=None) -> dict:
    """All ISTASH_* values: environment first (even when empty), then the config file."""
    env = os.environ if env is None else env
    vals = {k: v for k, v in env.items() if k.startswith("ISTASH_")}
    try:
        with open(config_path(env), encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    for k, v in parse_config(text).items():
        if k not in env:                            # environment wins
            vals[k] = v
    return vals


def save_config(key: str, value: str, env=None) -> str:
    """Add or replace one KEY=value line in the config file. Returns the file path."""
    path = config_path(env)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    pat = re.compile(r"^[ \t\n\v\f\r]*" + re.escape(key) + r"[ \t\n\v\f\r]*=")
    lines = [ln for ln in lines if not pat.match(ln)] + [f"{key}={value}"]
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(path + ".tmp", path)
    return path


@dataclass
class Settings:
    config_file: str
    remote: str
    remote_dir: str
    staging: str
    log_dir: str
    image_size: str
    band_mb: int
    keep_local: str
    compact: str
    force: str
    check: str
    verify_depth: str
    progress_secs: str
    passphrase_env: str
    mode: str = "stream"
    stream_limit: int = 32 * 1024 ** 3
    stream_reserve: int = 2 * 1024 ** 3
    old_sample: bool = False        # ISTASH_VERIFY_SAMPLE is set: it no longer does anything

    @property
    def rclone_opts(self) -> list:
        return ["--transfers", "4", "--checkers", "8", "--retries", "5", "--low-level-retries", "20",
                "--drive-chunk-size", "64M", "--stats", f"{self.progress_secs}s", "--stats-one-line",
                "--stats-log-level", "NOTICE"]


_SIZE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*([KMGT]?)(?:I?B)?$", re.IGNORECASE)


def parse_size(text: str) -> int | None:
    """"32G", "500M", "1.5T", "1048576" -> bytes (binary units); None if not a size."""
    m = _SIZE.match(text.strip())
    if not m:
        return None
    return int(float(m.group(1)) * 1024 ** " KMGT".index(m.group(2).upper() or " "))


def load(env=None) -> Settings:
    env = os.environ if env is None else env
    v = merged_values(env)

    def get(key, default):
        return v.get(key) or default                # empty value -> default, like ${X:-default}

    home = os.path.expanduser("~")
    try:
        tty = sys.stderr.isatty()
    except (AttributeError, ValueError):
        tty = False
    band = get("ISTASH_BAND_MB", "64")
    if not band.isdigit():
        from .log import die
        die(f"ISTASH_BAND_MB must be a number (got '{band}')")
    mode = get("ISTASH_MODE", "stream")
    if mode not in ("stream", "download"):
        from .log import die
        die(f"ISTASH_MODE must be 'stream' or 'download' (got '{mode}')")
    depth = get("ISTASH_VERIFY_DEPTH", "full")
    if depth not in DEPTHS:
        from .log import die
        die(f"ISTASH_VERIFY_DEPTH must be one of {', '.join(DEPTHS)} (got '{depth}')")
    sizes = {}
    for key, default in (("ISTASH_STREAM_LIMIT", "32G"), ("ISTASH_STREAM_RESERVE", "2G")):
        sizes[key] = parse_size(get(key, default))
        if sizes[key] is None:
            from .log import die
            die(f"{key} must be a size like 32G or 500M (got '{get(key, default)}')")
    return Settings(
        config_file=config_path(env),
        remote=get("ISTASH_REMOTE", "gdrive"),
        remote_dir=get("ISTASH_REMOTE_DIR", "iPhoneBackups"),
        staging=get("ISTASH_STAGING", f"{home}/Library/Caches/{LEGACY_ID}"),
        log_dir=get("ISTASH_LOG_DIR", f"{home}/Library/Logs/{LEGACY_ID}"),
        image_size=get("ISTASH_IMAGE_SIZE", "1t"),
        band_mb=int(band),
        keep_local=get("ISTASH_KEEP_LOCAL", "0"),
        compact=get("ISTASH_COMPACT", "1"),
        force=get("ISTASH_FORCE", "0"),
        check=get("ISTASH_CHECK", "1"),
        verify_depth=depth,
        progress_secs=get("ISTASH_PROGRESS_SECS", "10" if tty else "60"),
        passphrase_env=env.get("ISTASH_PASSPHRASE", ""),
        mode=mode,
        stream_limit=sizes["ISTASH_STREAM_LIMIT"],
        stream_reserve=sizes["ISTASH_STREAM_RESERVE"],
        old_sample=bool(v.get("ISTASH_VERIFY_SAMPLE")),
    )
