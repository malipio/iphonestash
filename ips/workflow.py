"""The multi-step operations: backup, verify and import of one device."""
from __future__ import annotations

import contextlib
import getpass
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time

from . import about, crypto, device, image, names, paths, remote, stream
from .checker import NOT_DECRYPTED, ReportError, run_check
from .config import Settings
from .job import Job
from .log import Fatal, Tee, die, duration, human, log
from .run import child_env, run
from .stats import RunStats


def plist_get(path: str, key: str):
    try:
        with open(path, "rb") as f:
            v = plistlib.load(f).get(key)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    return None if v is None else str(v)


def finish_local(s: Settings, udid: str) -> None:
    """Delete the local copy unless asked to keep it."""
    if s.keep_local == "1" and os.path.isdir(paths.img_path(s, udid)):
        log(f"keeping local image (ISTASH_KEEP_LOCAL=1): {paths.img_path(s, udid)}")
    elif paths.remove_tree(paths.stage_dir(s, udid)):
        log("local copy deleted")


def check_backup(s: Settings, directory: str, udid: str, out, depth="image", password=None, details=None,
                 alive=None) -> int:
    try:
        return run_check(directory, udid=udid, depth=depth, password=password, out=out,
                         progress_secs=s.progress_secs, details=details, alive=alive)
    except (crypto.TempFileError, ReportError) as e:
        die(f"could not check the backup: {e} — this says nothing about the backup itself")


def ask_backup_password(directory: str) -> str:
    """The iPhone backup password: BACKUP_PASSWORD, or asked when the backup is encrypted.
    Empty = check without decrypting."""
    pw = os.environ.get("BACKUP_PASSWORD", "")
    if pw:
        return pw
    if plist_get(os.path.join(directory, "Manifest.plist"), "IsEncrypted") != "true":
        return ""
    if sys.stdin.isatty():
        return getpass.getpass("iPhone backup password for a full check (Enter = skip decryption checks): ",
                               stream=sys.stderr)
    log("encrypted backup and no BACKUP_PASSWORD set — decryption checks skipped")
    return ""


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


# ---------------------------------------------------------------- backup
def backup_device(s: Settings, job: Job, udid: str) -> None:
    stage, img, mnt = paths.stage_dir(s, udid), paths.img_path(s, udid), paths.mnt_path(s, udid)

    net = device.resolve_conn(udid)
    name = device.dinfo(udid, net, "-k", "DeviceName")
    if name is None:
        die(f"cannot talk to {udid} — unlock the iPhone and tap 'Trust' (or run: idevicepair -u {udid} pair)")
    model = device.dinfo(udid, net, "-k", "ProductType") or ""
    ios = device.dinfo(udid, net, "-k", "ProductVersion") or ""
    log(f"=== {name} ({names.model_name(model)}, iOS {ios}) {udid}{' via Wi-Fi' if net else ''}")
    if device.dinfo(udid, net, "-q", "com.apple.mobile.backup", "-k", "WillEncrypt") != "true":
        log("WARNING: iPhone backup encryption is OFF — saved passwords, Health and Wi-Fi data are not backed up.")
        log(f"         Turn on 'Encrypt local backup' once in Finder (or: idevicebackup2 -u {udid} -i encryption on).")

    job.take_lock(udid)
    if image.is_mounted(mnt):
        die(f"image is mounted by '{paths.PROG} mount' — run: {paths.PROG} unmount {udid}")
    os.makedirs(stage, exist_ok=True)

    # 0. finish an upload interrupted in a previous run (to the folder name it was using)
    if paths.pending(s, udid):
        log("resuming an interrupted upload first")
        remote.upload(s, udid, remote.stage_rname(s, udid))

    # changed bands of a streamed run that crashed before its upload started: never upload those
    shutil.rmtree(paths.pending_bands(s, udid), ignore_errors=True)

    # 1. attach (from here until the upload starts, an error or Ctrl-C deletes the local copy)
    log("[1/5] getting the image")
    job.discard = stage
    if remote.remote_has(remote.r_marker(s, udid)) and s.force != "1":
        die("the Drive copy is marked incomplete (an upload was interrupted on another Mac?). "
            "Set ISTASH_FORCE=1 to use it anyway.")
    rname = names.remote_label(name, model, udid)
    existing = remote.find_remote(s, udid)
    if existing and existing != rname:
        remote.rename_remote(s, existing, rname)    # phone renamed, or an older UDID-only folder
    stats = RunStats(s, udid, s.mode if existing else "first")
    if existing and s.mode == "stream":
        _backup_streamed(s, job, udid, rname, name, net, stats)
        return
    if existing:
        remote.download(s, udid, rname)
        stats.before_attach(img)
    else:
        device.check_space(s, udid, 0)
        log("no backup on Drive yet — creating a new encrypted image")
        shutil.rmtree(img, ignore_errors=True)
        image.create(s, img, names.clean_label(name))
    job.mnt = mnt
    image.attach(s, img, mnt)
    stats.attached(job, img, mnt)

    # 2. backup
    os.makedirs(s.log_dir, exist_ok=True)
    blog = f"{s.log_dir}/{udid}-{_stamp()}.log"
    log(f"[2/5] backing up the iPhone — keep it unlocked; it may ask for its passcode. Log: {blog}")
    rc = _tee_run(["idevicebackup2", "-u", udid, *net, "backup", mnt], blog)
    with open(blog, encoding="utf-8", errors="replace") as f:
        succeeded = "Backup Successful" in f.read()
    if rc != 0 or not succeeded:
        die(f"backup failed (exit {rc}) — Google Drive still holds the previous backup. See {blog}")
    stats.backed_up(job, mnt)

    # 2b. check the new backup is complete before it can replace the one on Drive
    if s.check == "1":
        log("[3/5] checking the new backup")
        with open(blog, "a", encoding="utf-8") as f:
            rc = check_backup(s, f"{mnt}/{udid}", udid, Tee(sys.stderr, f))
        if rc != 0:
            die(f"the new backup failed its check — NOT uploaded; Google Drive keeps the previous backup. See {blog}")
    image.detach(mnt)
    job.mnt = ""

    # 3. detach: compact, check the file system, upload, clean up
    if s.compact == "1" or s.check == "1":
        log("[4/5] compacting and checking the image")
    if s.compact == "1" and image.on_battery():
        log("not compacting: the Mac is on battery power and hdiutil only compacts on AC power "
            "(nothing is lost; a later ISTASH_MODE=download run on AC power reclaims the space)")
    elif s.compact == "1":
        if not job.progress("compacting", image.compact, s, img):
            die("compacting the image failed — local copy discarded, Drive untouched. Retry with ISTASH_COMPACT=0.")
    if s.check == "1":
        if not job.progress("checking the file system", image.fsck, s, img, f"{blog}.fsck", job):
            die(f"the image file system check failed — NOT uploaded; Google Drive keeps the previous backup. "
                f"See {blog}.fsck")
    stats.save_local()
    job.discard = ""
    log("[5/5] uploading changes to Google Drive")
    remote.upload(s, udid, rname)
    finish_local(s, udid)
    log(f"=== {name}: done — on Drive as '{rname}'")


def _tee_run(cmd, logfile: str, guard=None) -> int:
    """Run cmd, copying its output (stdout + stderr) to our stdout and to logfile.
    guard: a stream.DiskGuard that may stop the process when the disk runs low."""
    with open(logfile, "wb") as f, subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                    stderr=subprocess.STDOUT, env=child_env()) as p:
        if guard is not None:
            guard.proc = p
        f.write(f"{about()}\n".encode())
        out = sys.stdout.buffer
        for line in p.stdout:
            out.write(line)
            out.flush()
            f.write(line)
            f.flush()
        return p.wait()


def _backup_streamed(s: Settings, job: Job, udid: str, rname: str, name: str, net: list,
                     stats: RunStats) -> None:
    """Back up into the image on Drive through a stream mount; upload only the changed bands.
    Step 1 of backup_device (lock, pending upload, markers, renaming) is already done."""
    mnt, bands = paths.mnt_path(s, udid), paths.pending_bands(s, udid)
    stream.check_space(s)
    os.makedirs(s.log_dir, exist_ok=True)
    blog = f"{s.log_dir}/{udid}-{_stamp()}.log"
    log(f"streaming '{names.display_name(rname)}' from Drive — only the parts needed are downloaded")
    before = stream.listing(s, rname)
    st = stream.Stream(s, udid, rname, f"{blog}.rclone")
    job.stream = st
    st.start()
    guard = st.guard = stream.DiskGuard(s, st.cache).start()
    job.mnt = mnt
    image.attach(s, st.mp, mnt)
    stats.attached(job, st.mp, mnt)
    guard.fail_if_tripped()

    log(f"[2/5] backing up the iPhone — keep it unlocked; it may ask for its passcode. Log: {blog}")
    rc = _tee_run(["idevicebackup2", "-u", udid, *net, "backup", mnt], blog, guard)
    guard.proc = None
    guard.fail_if_tripped()
    with open(blog, encoding="utf-8", errors="replace") as f:
        succeeded = "Backup Successful" in f.read()
    if rc != 0 or not succeeded:
        die(f"backup failed (exit {rc}) — Google Drive still holds the previous backup. See {blog}")
    stats.backed_up(job, mnt)

    if s.check == "1":
        log("[3/5] checking the new backup")
        with open(blog, "a", encoding="utf-8") as f:
            rc = check_backup(s, f"{mnt}/{udid}", udid, Tee(sys.stderr, f))
        if rc != 0:
            die(f"the new backup failed its check — NOT uploaded; Google Drive keeps the previous backup. See {blog}")
    image.detach(mnt)
    job.mnt = ""
    if s.check == "1":
        log("[4/5] checking the image (file system check over the stream)")
        if not job.progress("checking the file system", image.fsck, s, st.mp, f"{blog}.fsck", job):
            die(f"the image file system check failed — NOT uploaded; Google Drive keeps the previous backup. "
                f"See {blog}.fsck")
    guard.fail_if_tripped()
    st.stop()
    job.stream = None
    if stream.listing(s, rname) != before:
        die("the backup on Drive changed during this run (another Mac, or a manual change?) — nothing "
            f"uploaded. Run '{paths.PROG} verify {udid}' before the next backup.")
    count, size = st.collect(bands)
    stats.save_streamed(before, bands)
    # job.discard stays: a failure before the upload has written its pending-upload marker still
    # deletes everything; after that, the marker keeps the bands for 'resume'
    if count == 0:
        shutil.rmtree(bands, ignore_errors=True)
        log("[5/5] nothing changed in the image — nothing to upload")
    else:
        log(f"[5/5] uploading {count} changed band(s), {human(size)}, to Google Drive")
        remote.upload(s, udid, rname)
    finish_local(s, udid)
    log(f"=== {name}: done — on Drive as '{rname}'")


# ---------------------------------------------------------------- verify
class VerifyReport:
    """The report file of one `verify`: everything said here also goes to the log on screen."""

    def __init__(self, s: Settings, udid: str):
        self.path = f"{s.log_dir}/{udid}-verify-{_stamp()}.log"

    def __enter__(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self.f = open(self.path, "w", encoding="utf-8", errors="backslashreplace")
        except OSError as e:
            self._failed(e)
        self._write(f"{about()}\n")
        return self

    def _failed(self, e: OSError):
        die(f"cannot write the report {self.path} ({e.strerror or type(e).__name__}) — not verified")

    def _write(self, text: str) -> None:
        try:
            self.f.write(text)
            self.f.flush()
        except OSError as e:
            self._failed(e)

    def __exit__(self, kind, e, tb):
        with contextlib.suppress(OSError):              # a full disk: already reported, by _write() or the checker
            if kind:                                    # other errors by type only: they may name a file
                self.f.write(f"ERROR: {e}\n" if kind is Fatal else f"STOPPED: {kind.__name__}\n")
            self.f.flush()
        with contextlib.suppress(OSError):
            self.f.close()
        log(f"report saved to {self.path}")
        return False

    def say(self, msg: str) -> None:
        self._write(msg + "\n")
        log(msg)

    def result(self, udid: str, depth: str, failed: bool, decrypted: bool) -> None:
        if failed:
            die(f"=== {udid}: verification FAILED")
        self.say(f"=== {udid}: verification passed{'' if depth == 'full' else f' (--depth {depth})'}"
                 f"{'' if decrypted else f', but {NOT_DECRYPTED}'}")


def _check_contents(s: Settings, rep: VerifyReport, directory: str, udid: str, depth: str, alive=None) -> tuple:
    """(failed, decrypted) of the backup folder, checked to the given depth."""
    pw = "" if depth == "image" else ask_backup_password(directory)
    rc = check_backup(s, directory, udid, Tee(sys.stdout, rep.f), depth="files" if depth == "full" else depth,
                      password=pw, details=f"{rep.path}.details.tsv", alive=alive)
    skipped = depth != "image" and not pw and plist_get(f"{directory}/Manifest.plist", "IsEncrypted") == "true"
    return rc != 0, not skipped


def _verify_image(s: Settings, job: Job, rep: VerifyReport, udid: str, img: str, depth: str, step: int, steps: int,
                  st=None) -> tuple:
    """The image, then the backup in it. img is a whole local image, or the mount of the stream st.
    Returns (failed, decrypted)."""
    mnt = paths.mnt_path(s, udid)
    rep.say(f"[{step}/{steps}] image — open the encrypted image and check its file system (fsck_hfs)")
    if not job.progress("checking the file system", image.fsck, s, img, f"{rep.path}.fsck", job, True):
        if st:
            st.check(error=True, now=True)
        with contextlib.suppress(OSError), open(f"{rep.path}.fsck", encoding="utf-8", errors="replace") as f:
            sys.stderr.write("".join(f.readlines()[-5:]))
        die(f"file system check FAILED — see {rep.path}.fsck")
    rep.say("      file system OK")
    rep.say(f"[{step + 1}/{steps}] mount read-only")
    if st:
        st.check()
    job.mnt = mnt
    image.attach(s, img, mnt, readonly=True)
    if not os.path.isdir(f"{mnt}/{udid}"):
        if st:
            st.check(error=True, now=True)
        die(f"the image does not contain a backup folder for {udid}")
    rep.say(f"[{step + 2}/{steps}] backup contents")
    failed, decrypted = _check_contents(s, rep, f"{mnt}/{udid}", udid, depth, st.check if st else None)
    if st:
        st.check(error=failed, now=failed)
    image.detach(mnt)
    job.mnt = ""
    return failed, decrypted


def verify_one(s: Settings, job: Job, udid: str, depth: str) -> bool:
    """Check one backup on Drive; dies if it fails. Returns False if it could not be decrypted (no password)."""
    stage, img = paths.stage_dir(s, udid), paths.img_path(s, udid)
    rname = remote.find_remote(s, udid)
    if not rname:
        die(f"no backup of {udid} on {s.remote}:{s.remote_dir}")
    log(f"=== verifying '{names.display_name(rname)}' ({udid}), depth: {depth}")
    job.take_lock(udid)
    if image.is_mounted(paths.mnt_path(s, udid)):
        die(f"image is mounted — run: {paths.PROG} unmount {udid}")
    if paths.pending(s, udid):
        die(f"an upload is pending — run '{paths.PROG} resume {udid}' first")
    if remote.remote_has(remote.r_marker(s, udid)):
        die(f"the Drive copy is marked incomplete (interrupted upload) — run '{paths.PROG} resume' "
            f"on the Mac that uploaded it")
    if depth == "full":
        stream.need_md5(s)
    os.makedirs(stage, exist_ok=True)
    with VerifyReport(s, udid) as rep:
        if s.mode == "stream":
            failed, decrypted = _verify_streamed(s, job, rep, udid, rname, depth)
        else:
            job.discard = stage
            rep.say("[1/4] download — rclone checks every band against Google Drive's MD5 checksum")
            remote.download(s, udid, rname, checksum=depth == "full")
            failed, decrypted = _verify_image(s, job, rep, udid, img, depth, 2, 4)
        job.discard = ""
        finish_local(s, udid)
        rep.result(udid, depth, failed, decrypted)
    return decrypted


def _verify_streamed(s: Settings, job: Job, rep: VerifyReport, udid: str, rname: str, depth: str) -> tuple:
    """Check the image on Drive through a read-only stream mount, then the MD5 of every band."""
    # a local image kept by ISTASH_KEEP_LOCAL=1 isn't used here: don't delete it when this check fails
    kept = s.keep_local == "1" and os.path.isdir(paths.img_path(s, udid))
    job.discard = stream.cache_dir(s, udid) if kept else paths.stage_dir(s, udid)
    stream.check_space(s, readonly=True)
    steps, start = 4 if depth == "full" else 3, time.monotonic()
    before = stream.listing(s, rname)
    sizes = {path: size for path, size, _ in before}
    total = sum(sizes.values())
    log(f"streaming '{names.display_name(rname)}' ({human(total)}) from Drive, read-only")
    st = stream.Stream(s, udid, rname, f"{rep.path}.rclone", readonly=True)
    st.before = before
    job.stream = st
    st.start()
    st.guard = stream.DiskGuard(s, st.cache, readonly=True)
    st.guard.check()
    st.guard.start()
    failed, decrypted = _verify_image(s, job, rep, udid, st.mp, depth, 1, steps, st)
    st.guard.stop()                                     # from here on, nothing more is written
    fetched = st.fetched_bytes()
    st.stop()
    job.stream = None
    shutil.rmtree(st.cache, ignore_errors=True)
    if fetched is not None:
        rep.say(f"      read {human(fetched)} from Drive in {duration(time.monotonic() - start)}; "
                f"the image has {human(total)}")
    st.unchanged()
    if depth != "full":
        return failed, decrypted
    if failed:
        rep.say("[4/4] bands — NOT checked, because the contents failed")
        return failed, decrypted
    rep.say("[4/4] bands — read every band and compare it with Google Drive's MD5 checksum")
    start = time.monotonic()
    bad = stream.md5_check(s, job, rname, sizes, f"{rep.path}.rclone")
    st.unchanged()
    for path, problem in bad:
        rep.say(f"      FAIL  {path}: {problem}")
    if not bad:
        rep.say(f"      all {stream.count_bands(sizes):,} bands match ({human(total)} in "
                f"{duration(time.monotonic() - start)})")
    return bool(bad), decrypted


def verify_local(s: Settings, src: str, depth: str) -> None:
    """Check a backup folder on this Mac; dies if it fails. Without an image there are no bands to check."""
    src = os.path.abspath(src)
    if not os.access(f"{src}/Info.plist", os.R_OK):
        die(f"cannot read {src}/Info.plist — not a backup folder, or no access (MobileSync needs Full Disk Access)")
    udid = plist_get(f"{src}/Info.plist", "Target Identifier") or os.path.basename(src)
    depth = "files" if depth == "full" else depth
    with VerifyReport(s, re.sub(r"[^A-Za-z0-9-]", "_", udid)) as rep:
        failed, decrypted = _check_contents(s, rep, src, udid, depth)
        rep.result(udid, depth, failed, decrypted)


# ---------------------------------------------------------------- import
def tee_stderr(logfile: str):
    """From now on, everything written to fd 2 (ours and child processes') also goes to logfile.
    The tee runs in its own session so Ctrl-C doesn't stop it before clean-up has logged."""
    orig = os.dup(2)
    p = subprocess.Popen(["tee", "-a", logfile], stdin=subprocess.PIPE, stdout=orig,
                         start_new_session=True)
    sys.stderr.flush()
    os.dup2(p.stdin.fileno(), 2)
    p.stdin.close()
    os.close(orig)
    return p


_RCLONE_CHECKS = re.compile(r"^Checks:\s+([0-9]+)\s*/\s*([0-9]+),\s*([0-9]+%)")


def verify_copy(s: Settings, src: str, dst: str) -> int:
    """Compare two folders file by file (MD5 of every file, missing/extra files), with progress."""
    with subprocess.Popen(["rclone", "check", src, dst, "--checkers", "8", "--stats", f"{s.progress_secs}s",
                           "--stats-log-level", "NOTICE"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, env=child_env()) as p:
        for line in p.stdout:
            line = line.rstrip("\n")
            m = _RCLONE_CHECKS.match(line)
            if m:
                log(f"      verifying: {m.group(1)} of {m.group(2)} files ({m.group(3)})")
            elif "ERROR" in line or "differences found" in line or "files missing" in line:
                parts = line.split(" ", 2)
                log(f"      {parts[2] if len(parts) == 3 else line}")   # rclone's own date/time removed
        return p.wait()


def import_backup(s: Settings, job: Job, src: str, udid_arg: str = "") -> None:
    src = src.rstrip("/") or src
    if not os.access(f"{src}/Info.plist", os.R_OK):
        die(f"cannot read {src}/Info.plist — not a backup folder, or no access (the MobileSync folder needs "
            f"Full Disk Access for your terminal app)")
    if not (os.path.isfile(f"{src}/Manifest.db") and os.path.isfile(f"{src}/Status.plist")):
        die(f"{src} is not a complete iPhone backup (expected Info.plist, Manifest.db and Status.plist)")
    if os.path.lexists(f"{src}/Snapshot"):
        die(f"{src} holds an unfinished backup (Snapshot folder) — let a Finder backup complete first")

    udid = udid_arg or plist_get(f"{src}/Info.plist", "Target Identifier") or os.path.basename(src)
    if not re.fullmatch(r"[A-Za-z0-9-]{20,}", udid):
        die("could not determine the iPhone UDID — pass it as the second argument")

    # everything from here on is also written to a log file
    os.makedirs(s.log_dir, exist_ok=True)
    ilog = f"{s.log_dir}/{udid}-import-{_stamp()}.log"
    tee_stderr(ilog)
    log(about())
    name = plist_get(f"{src}/Info.plist", "Device Name") or "?"
    model = plist_get(f"{src}/Info.plist", "Product Type") or "?"
    log(f"=== importing backup of {name} ({names.model_name(model)}, {udid}), last backed up "
        f"{plist_get(f'{src}/Info.plist', 'Last Backup Date') or '?'}")
    log(f"    log: {ilog}")
    if os.path.basename(src) != udid:
        log(f"note: folder name '{os.path.basename(src)}' differs from UDID {udid} (normal for a renamed copy)")

    stats = RunStats(s, udid, "import")
    log("[1/5] checking the Finder backup")
    if check_backup(s, src, udid, sys.stderr) != 0:
        die(f"{src} failed the backup check — not imported")
    du = job.progress("measuring its size", lambda: run(["du", "-sk", src], capture=True))
    nbytes = int(du.stdout.split()[0]) * 1024
    log(f"      {human(nbytes)}")

    stage, img, mnt = paths.stage_dir(s, udid), paths.img_path(s, udid), paths.mnt_path(s, udid)
    job.take_lock(udid)
    if image.is_mounted(mnt):
        die(f"image is mounted — run: {paths.PROG} unmount {udid}")
    if paths.pending(s, udid):
        die(f"an upload is pending for {udid} — run: {paths.PROG} resume {udid}")
    rname = names.remote_label(name, model, udid)
    existing = remote.find_remote(s, udid)
    if existing:
        if s.force != "1":
            die(f"Google Drive already has a backup for this iPhone ('{existing}'); importing would REPLACE it. "
                f"Set ISTASH_FORCE=1 to do that.")
        if existing != rname:
            remote.rename_remote(s, existing, rname)

    os.makedirs(stage, exist_ok=True)
    shutil.rmtree(paths.pending_bands(s, udid), ignore_errors=True)
    device.check_space(s, udid, nbytes)
    log("[2/5] creating the encrypted image")
    job.discard = stage
    shutil.rmtree(img, ignore_errors=True)
    image.create(s, img, names.clean_label(name))
    job.mnt = mnt
    image.attach(s, img, mnt)
    stats.attached(job, img, mnt)
    log(f"[3/5] copying {human(nbytes)} into the image")
    base = device.used_bytes(mnt)
    job.progress("copying", run, ["ditto", src, f"{mnt}/{udid}"],
                 total=nbytes, measure=lambda: device.used_bytes(mnt) - base)
    log("[4/5] verifying the copy (checksum of every file on both sides)")
    if verify_copy(s, src, f"{mnt}/{udid}") != 0:
        die(f"the copy differs from the source — nothing was uploaded. See {ilog}")
    stats.backed_up(job, mnt)
    image.detach(mnt)
    job.mnt = ""
    stats.save_local()
    job.discard = ""
    log("[5/5] uploading to Google Drive")
    remote.upload(s, udid, rname)
    finish_local(s, udid)
    log(f"=== imported as '{rname}'. The Finder backup at {src} was not changed; delete it once you have")
    log(f"    run '{paths.PROG} backup' successfully (and ideally tested a restore).")
