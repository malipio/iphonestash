"""Google Drive (rclone) side: listing, lookup, markers, download and upload."""
from __future__ import annotations

import json
import os
import subprocess

from . import device, names, paths
from .config import Settings
from .log import die, human, log
from .run import child_env, need, out, run


def need_rclone(s: Settings, prog: str) -> None:
    need("rclone", "rclone")
    remotes = out(["rclone", "listremotes"], check=False, stderr="null").splitlines()
    if f"{s.remote}:" not in remotes:
        die(f"rclone remote '{s.remote}:' not found — run: {prog} init --remote <name>")


def r_path(s: Settings, folder: str) -> str:
    return f"{s.remote}:{s.remote_dir}/{folder}"


def r_marker(s: Settings, udid: str) -> str:
    return f"{s.remote}:{s.remote_dir}/{udid}.incomplete"


def _rclone(*args):
    p = subprocess.run(["rclone", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, env=child_env())
    return p.returncode, p.stdout


def remote_listing(s: Settings) -> list:
    """Backup folder names on Drive. Dies if Drive is unreachable."""
    rc, o = _rclone("lsf", "--dirs-only", f"{s.remote}:{s.remote_dir}")
    if rc == 0:
        folders = [ln[:-1] if ln.endswith("/") else ln for ln in o.splitlines()]
        return [f for f in folders if f.endswith(".sparsebundle")]
    if rc == 3:                                     # folder doesn't exist yet: no backups
        return []
    die(f"cannot reach {s.remote}:{s.remote_dir} (rclone exit {rc}): {o.strip()}")


def remote_has(path: str) -> bool:
    """True = exists, False = absent; any other rclone error (network, auth) is fatal so that
    an unreachable Drive is never mistaken for "no backup yet"."""
    rc, o = _rclone("lsf", "--max-depth", "1", path)
    if rc == 0:
        return bool(o.strip())
    if rc == 3:
        return False
    die(f"cannot reach {path} (rclone exit {rc}): {o.strip()}")


def remote_bytes(s: Settings, folder: str) -> int:
    o = out(["rclone", "size", "--json", r_path(s, folder)])
    return int(json.loads(o).get("bytes", 0))


def find_remote(s: Settings, udid: str) -> str:
    """UDID -> its folder name on Drive ("" if none)."""
    found = [f for f in remote_listing(s) if names.udid_of_folder(f) == udid]
    if len(found) > 1:
        die(f"Google Drive has {len(found)} backup folders for {udid} — keep one and delete the "
            f"others in {s.remote}:{s.remote_dir}")
    return found[0] if found else ""


def rename_remote(s: Settings, old: str, new: str) -> None:
    """Server-side rename on Drive (no re-upload)."""
    log(f"renaming on Drive: '{old}' -> '{new}'")
    run(["rclone", "moveto", r_path(s, old), r_path(s, new)])


def stage_rname(s: Settings, udid: str) -> str:
    """Drive folder name used by the local copy (for resuming uploads)."""
    try:
        with open(os.path.join(paths.stage_dir(s, udid), "remote-name"), encoding="utf-8") as f:
            name = f.read().strip()
    except OSError:
        name = ""
    return name or find_remote(s, udid) or f"{udid}.sparsebundle"


def resolve_udid(s: Settings, arg: str) -> str:
    """UDID, or any unique part of a backup's name ("Alex", "15 Pro") -> UDID."""
    if os.path.isdir(paths.stage_dir(s, arg)):
        return arg
    low = arg.lower()
    matches = []
    for f in remote_listing(s):
        if names.udid_of_folder(f) == arg:
            return arg
        if low in f.lower():
            matches.append(f)
    if not matches:
        die(f"no backup on Drive matches '{arg}' (see: {paths.PROG} list)")
    if len(matches) > 1:
        die(f"'{arg}' matches several backups — be more specific:\n" + "\n".join(matches))
    return names.udid_of_folder(matches[0])


def download(s: Settings, udid: str, folder: str, checksum: bool = False) -> None:
    """Download the whole image. rclone checks the MD5 of every band it transfers; checksum=True also compares
    the bands that a kept local copy already has, instead of trusting their size and date."""
    rbytes = remote_bytes(s, folder)
    device.check_space(s, udid, rbytes)
    log(f"downloading '{names.display_name(folder)}' from Drive ({human(rbytes)})")
    stage = paths.stage_dir(s, udid)
    os.makedirs(stage, exist_ok=True)
    with open(os.path.join(stage, "remote-name"), "w", encoding="utf-8") as f:
        f.write(folder + "\n")
    run(["rclone", "sync", r_path(s, folder), paths.img_path(s, udid), *s.rclone_opts,
         *(["--checksum"] if checksum else [])])


def upload(s: Settings, udid: str, folder: str) -> None:
    """Upload the (unmounted) local image; resumable through the pending-upload marker."""
    from . import image
    stage, img, bands = paths.stage_dir(s, udid), paths.img_path(s, udid), paths.pending_bands(s, udid)
    streamed = os.path.isdir(bands)         # a streamed backup: only its changed bands are here
    if not streamed and not os.path.isdir(img):
        die(f"nothing to upload: {img} is missing")
    if image.is_mounted(paths.mnt_path(s, udid)):
        die("refusing to upload a mounted image")
    with open(os.path.join(stage, "remote-name"), "w", encoding="utf-8") as f:
        f.write(folder + "\n")
    open(os.path.join(stage, "pending-upload"), "a").close()
    run(["rclone", "mkdir", f"{s.remote}:{s.remote_dir}"])
    run(["rclone", "touch", r_marker(s, udid)])
    log(f"uploading changes to {r_path(s, folder)}")
    if streamed:
        # copy, not sync: the rest of the bundle stays as it is on Drive; --checksum skips bands that
        # already arrived in an interrupted earlier attempt
        run(["rclone", "copy", bands, r_path(s, folder), "--checksum", *s.rclone_opts,
             "--drive-stop-on-upload-limit"])
    else:
        run(["rclone", "sync", img, r_path(s, folder), *s.rclone_opts, "--drive-stop-on-upload-limit"])
    run(["rclone", "deletefile", r_marker(s, udid)])
    os.remove(os.path.join(stage, "pending-upload"))
    log("upload complete")
