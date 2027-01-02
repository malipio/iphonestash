"""Command line: commands, arguments, usage text and exit codes (0, 1, 2 for usage, 130 on Ctrl-C)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import traceback

from . import __version__, about, config, device, image, names, paths, remote, workflow
from .config import KC_ACCOUNT, KC_SERVICE, Settings
from .job import Job
from .log import Fatal, die, human, log
from .run import need, ok, out, run


def size_text(n: int) -> str:
    """Bytes as a setting value: 34359738368 -> "32G"."""
    for unit, mult in (("T", 1024 ** 4), ("G", 1024 ** 3), ("M", 1024 ** 2), ("K", 1024)):
        if n >= mult and n % mult == 0:
            return f"{n // mult}{unit}"
    return str(n)


def usage(s: Settings) -> str:
    p = paths.PROG
    return f"""{p} {__version__} — back up iPhones into per-device encrypted disk images on Google Drive.

Usage: {p} <command> [args]      ({p} --version: show the version)

  init [--remote NAME]  pick the rclone remote (saved in the config file), store the image passphrase
  devices            list connected iPhones (USB and Wi-Fi)
  backup [NAME|UDID...]  stream the image from Drive -> backup -> check -> upload changed bands
                     (default: all connected; ISTASH_MODE=download downloads it whole first)
  list               list backups on Google Drive
  resume [NAME|UDID...]  finish interrupted uploads (default: all pending)
  import FOLDER [UDID]  move an existing Finder backup folder to Drive (next backup continues it)
  verify [--depth image|index|files|full] [NAME|UDID...]
                     check backups on Drive, without downloading them to the disk (default: all
                     backups, full: every file in them and the MD5 of every band)
  verify [--depth ...] --local FOLDER
                     check a backup folder on this Mac (e.g. a Finder backup)
  mount NAME|UDID    download a backup and mount it (to browse or restore); never uploaded
  unmount NAME|UDID  unmount and delete the local copy

Backups on Drive are named "<iPhone name> (<model>) [<UDID>]". NAME can be any unique part of
that name, e.g. "Alex" or "15 Pro".

For encrypted backups, verify asks for the iPhone backup password (or set BACKUP_PASSWORD).

Settings (environment variables, or ISTASH_*=value lines in {s.config_file}):
  ISTASH_REMOTE={s.remote} ISTASH_REMOTE_DIR={s.remote_dir}
  ISTASH_STAGING={s.staging}
  ISTASH_MODE={s.mode}
  ISTASH_STREAM_LIMIT={size_text(s.stream_limit)} ISTASH_STREAM_RESERVE={size_text(s.stream_reserve)}
  ISTASH_KEEP_LOCAL={s.keep_local} ISTASH_COMPACT={s.compact} ISTASH_FORCE={s.force}
  ISTASH_IMAGE_SIZE={s.image_size} ISTASH_BAND_MB={s.band_mb}
  ISTASH_CHECK={s.check} ISTASH_VERIFY_DEPTH={s.verify_depth} ISTASH_PROGRESS_SECS={s.progress_secs}
  Any rclone flag can be set as RCLONE_<FLAG>, e.g. RCLONE_BWLIMIT=10M
"""


def caffeinate() -> None:
    """Keep the Mac awake while we run."""
    try:
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL)
    except OSError:
        pass


def each_device(s: Settings, udids, fn) -> tuple:
    """Run fn(s, job, udid) per device; a failure doesn't stop the others, Ctrl-C does."""
    failed = 0
    for u in udids:
        try:
            with Job(s) as job:
                fn(s, job, u)
        except Fatal:
            failed += 1
        except Exception as e:  # noqa: BLE001 — a bug: report it and carry on with the next device
            traceback.print_exc()
            log(f"ERROR: {u}: unexpected error: {e}")
            failed += 1
    return failed, len(udids)


# ---------------------------------------------------------------- commands
def choose_remote(s: Settings, want: str) -> None:
    """--remote NAME, else the configured one if it exists, else the only Google Drive remote,
    else ask. Saves the choice to the config file."""
    rows = []
    for ln in out(["rclone", "listremotes", "--long"], check=False, stderr="null").splitlines():
        parts = ln.split()
        if parts:
            rows.append((parts[0].rstrip(":"), parts[1] if len(parts) > 1 else ""))
    names_ = [r[0] for r in rows]
    if not rows:
        die("no rclone remotes configured — run 'rclone config' and create a Google Drive remote")
    if want:
        if want not in names_:
            die(f"rclone has no remote named '{want}'. Available: {' '.join(names_)}")
        s.remote = want
    elif s.remote not in names_:
        drives = [n for n, t in rows if t == "drive"]
        if len(drives) == 1:
            s.remote = drives[0]
            log(f"using the Google Drive remote '{s.remote}:'")
        elif sys.stdin.isatty():
            sys.stderr.write("rclone remotes:\n" + "".join(f"  {n} {t}\n" for n, t in rows))
            sys.stderr.flush()
            choice = input("Which remote should hold the backups? ")
            if choice not in names_:
                die(f"no remote named '{choice}'")
            s.remote = choice
        else:
            die(f"remote '{s.remote}:' not found — run: {paths.PROG} init --remote <name>")
    kind = dict(rows).get(s.remote, "")
    if kind != "drive":
        log(f"note: '{s.remote}:' is not a Google Drive remote ({kind}) — that works, but it was built and "
            f"tested for Google Drive")
    path = config.save_config("ISTASH_REMOTE", s.remote)
    log(f"saved ISTASH_REMOTE={s.remote} in {path}")


def cmd_init(s: Settings, args) -> int:
    want = ""
    while args:
        if args[0] == "--remote" and len(args) >= 2 and args[1]:
            want, args = args[1], args[2:]
        elif args[0] == "--remote":
            die("--remote needs a name")
        else:
            die(f"usage: {paths.PROG} init [--remote NAME]")
    need("rclone", "rclone")
    choose_remote(s, want)
    remote.need_rclone(s, paths.PROG)
    device.need_idevice()
    log(f"rclone remote '{s.remote}:' found")
    if run(["rclone", "about", f"{s.remote}:"], check=False, stderr="null").returncode != 0:
        log("(could not read Drive quota)")
    if ok(["security", "find-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT]):
        log("image passphrase already stored in the Keychain")
    else:
        sys.stderr.write("""
Choose a passphrase for the encrypted backup images (one for all iPhones).
Also save it in your password manager: without it the backups on Google Drive
cannot be opened (for example if this Mac is lost). Do not change it later —
existing images keep the passphrase they were created with.

""")
        sys.stderr.flush()
        subprocess.run(["security", "add-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT,
                        "-l", "iPhone Google Drive backup image", "-w"], check=True)
        log("passphrase stored in the Keychain")
    os.makedirs(s.staging, exist_ok=True)
    os.makedirs(s.log_dir, exist_ok=True)
    open(os.path.join(s.staging, ".metadata_never_index"), "a").close()
    ok(["tmutil", "addexclusion", s.staging])       # keep temp images out of Time Machine
    log(f"ready — connect an iPhone and run: {paths.PROG} backup")
    return 0


def cmd_devices(s: Settings, args) -> int:
    device.need_idevice()
    fmt = "{:<24} {:<22} {:<7} {:<5} {:<10} {}"
    print(fmt.format("NAME", "MODEL", "IOS", "CONN", "ENCRYPTED", "UDID"))
    n = 0
    for u in device.all_devices():
        net = device.resolve_conn(u)

        def q(*a, default="?", u=u, net=net):
            v = device.dinfo(u, net, *a)
            return default if v is None else v
        print(fmt.format(q("-k", "DeviceName", default="?  (tap Trust)"),
                         names.model_name(q("-k", "ProductType", default="")),
                         q("-k", "ProductVersion"), "wifi" if net else "usb",
                         q("-q", "com.apple.mobile.backup", "-k", "WillEncrypt"), u), flush=True)
        n += 1
    if not n:
        log("no iPhone connected")
    return 0


def cmd_backup(s: Settings, args) -> int:
    remote.need_rclone(s, paths.PROG)
    device.need_idevice()
    image.load_pass(s)
    connected = device.all_devices()
    # A connected UDID is taken as is (its first backup isn't on Drive yet); anything else is matched by name.
    udids = [a if a in connected else remote.resolve_udid(s, a) for a in args] or connected
    if not udids:
        die("no iPhone connected (USB or Wi-Fi)")
    caffeinate()
    failed, total = each_device(s, udids, workflow.backup_device)
    if failed:
        die(f"{failed} of {total} device backups failed")
    log(f"all done ({total} device(s))")
    return 0


def cmd_list(s: Settings, args) -> int:
    remote.need_rclone(s, paths.PROG)
    listing = remote.remote_listing(s)
    if not listing:
        log(f"no backups on {s.remote}:{s.remote_dir} yet")
        return 0
    fmt = "{:<40} {:>10}  {:<19}  {:<8} {}"
    print(fmt.format("BACKUP", "SIZE", "LAST UPLOAD", "STATUS", "UDID"), flush=True)
    for f in listing:
        udid = names.udid_of_folder(f)
        times = out(["rclone", "lsf", "-R", "--files-only", "--format", "t", remote.r_path(s, f)]).splitlines()
        last = sorted(times)[-1] if times else ""
        status = "ok"
        if remote.remote_has(remote.r_marker(s, udid)):
            status = "INCOMPLETE upload"
        if paths.pending(s, udid):
            status += ", upload pending here"
        print(fmt.format(names.display_name(f), human(remote.remote_bytes(s, f)), last, status, udid), flush=True)
    return 0


def cmd_resume(s: Settings, args) -> int:
    remote.need_rclone(s, paths.PROG)
    udids = list(args)
    if not udids:
        try:
            entries = sorted(os.listdir(s.staging))
        except OSError:
            entries = []
        udids = [e for e in entries if os.path.isfile(os.path.join(s.staging, e, "pending-upload"))]
        if not udids:
            log("no interrupted uploads")
            return 0
    n = 0
    with Job(s) as job:
        for u in udids:
            u = remote.resolve_udid(s, u)
            if not paths.pending(s, u):
                log(f"{u}: nothing pending")
                continue
            job.take_lock(u)
            remote.upload(s, u, remote.stage_rname(s, u))
            workflow.finish_local(s, u)
            job.release_lock()
            n += 1
    log(f"resumed {n} upload(s)")
    return 0


def cmd_mount(s: Settings, args) -> int:
    if len(args) != 1:
        die(f"usage: {paths.PROG} mount NAME|UDID   (see: {paths.PROG} list)")
    remote.need_rclone(s, paths.PROG)
    image.load_pass(s)
    udid = remote.resolve_udid(s, args[0])
    mnt = paths.mnt_path(s, udid)
    if image.is_mounted(mnt):
        log(f"already mounted: {mnt}/{udid}")
        return 0
    with Job(s) as job:
        job.take_lock(udid)
        if paths.pending(s, udid):
            die(f"an upload is pending for {udid} — run '{paths.PROG} resume {udid}' first")
        rname = remote.find_remote(s, udid)
        if not rname:
            die(f"no backup of {udid} on {s.remote}:{s.remote_dir}")
        os.makedirs(s.staging, exist_ok=True)
        remote.download(s, udid, rname)
        image.attach(s, paths.img_path(s, udid), mnt)
    print(f"""
Mounted: {mnt}/{udid}
Changes made here are never uploaded. When finished: {paths.PROG} unmount {udid}

Restore to an iPhone (connected by USB):
  idevicebackup2 -u <TARGET-UDID> -s {udid} -i restore --system --settings "{mnt}"
Or restore with Finder: copy the folder "{mnt}/{udid}" into
  ~/Library/Application Support/MobileSync/Backup/   (needs Full Disk Access)
then Finder -> iPhone -> Restore Backup.""")
    return 0


def cmd_unmount(s: Settings, args) -> int:
    if len(args) != 1:
        die(f"usage: {paths.PROG} unmount NAME|UDID")
    udid = remote.resolve_udid(s, args[0])
    with Job(s) as job:
        job.take_lock(udid)
        image.detach(paths.mnt_path(s, udid))
        if paths.pending(s, udid):
            log(f"upload pending — local image kept (run: {paths.PROG} resume {udid})")
        else:
            workflow.finish_local(s, udid)
    return 0


def cmd_verify(s: Settings, args) -> int:
    depth, folder, wanted, args = s.verify_depth, "", [], list(args)
    while args:
        a = args.pop(0)
        if a == "--depth":
            depth = args.pop(0) if args else ""
            if depth not in config.DEPTHS:
                die(f"--depth needs one of: {', '.join(config.DEPTHS)}")
        elif a == "--local":
            folder = args.pop(0) if args else ""
            if not folder:
                die("--local needs a backup folder")
        elif a == "--sample":
            die("--sample is gone: verify now checks every file. To check less, use --depth index (or image)")
        elif a.startswith("-"):
            die(f"unknown option {a}")
        else:
            wanted.append(a)
    if s.old_sample:
        log("note: ISTASH_VERIFY_SAMPLE is ignored, verify now checks every file (see ISTASH_VERIFY_DEPTH)")
    if folder:
        if wanted:
            die("--local checks one folder on this Mac: it can't be combined with names of backups on Drive")
        caffeinate()
        workflow.verify_local(s, folder, depth)
        return 0
    remote.need_rclone(s, paths.PROG)
    image.load_pass(s)
    udids = [remote.resolve_udid(s, a) for a in wanted]
    if not udids:
        udids = [names.udid_of_folder(f) for f in remote.remote_listing(s)]
        if not udids:
            die(f"no backups on {s.remote}:{s.remote_dir}")
    caffeinate()
    undecrypted = []

    def one(s, job, udid):
        if not workflow.verify_one(s, job, udid, depth):
            undecrypted.append(udid)
    failed, total = each_device(s, udids, one)
    if failed:
        die(f"{failed} of {total} backups FAILED verification or could not be checked")
    log(f"all {total} backup(s) verified" + (f", {len(undecrypted)} of them NOT decrypted" if undecrypted else ""))
    return 0


def cmd_check(s: Settings, args) -> int:
    die(f"'check FOLDER' is now '{paths.PROG} verify --local FOLDER'")


def cmd_import(s: Settings, args) -> int:
    if not 1 <= len(args) <= 2:
        die(f"usage: {paths.PROG} import BACKUP_FOLDER [UDID]")
    remote.need_rclone(s, paths.PROG)
    image.load_pass(s)
    with Job(s) as job:
        workflow.import_backup(s, job, args[0], args[1] if len(args) > 1 else "")
    return 0


COMMANDS = {
    "init": cmd_init, "devices": cmd_devices, "backup": cmd_backup, "list": cmd_list,
    "resume": cmd_resume, "mount": cmd_mount, "unmount": cmd_unmount, "umount": cmd_unmount,
    "import": cmd_import, "verify": cmd_verify, "check": cmd_check,
}


def _sigterm(signum, frame):
    raise KeyboardInterrupt


def main(argv=None, prog=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if prog:
        paths.PROG = prog
    signal.signal(signal.SIGTERM, _sigterm)
    cmd, args = (argv[0], argv[1:]) if argv else ("help", [])
    if cmd in ("version", "--version"):
        sys.stdout.write(f"{paths.PROG} {__version__}\n")
        return 0
    try:
        s = config.load()
        if cmd in ("backup", "resume", "verify"):     # import logs it itself, once its log file is open
            log(about())
        if cmd in ("help", "-h", "--help"):
            sys.stdout.write(usage(s))
            return 0
        fn = COMMANDS.get(cmd)
        if fn is None:
            sys.stdout.write(usage(s))
            return 2
        return fn(s, args)
    except Fatal:
        return 1
    except KeyboardInterrupt:
        log("interrupted")
        return 130
    except BrokenPipeError:
        return 1
    finally:
        try:
            sys.stdout.flush()
        except Exception:  # noqa: BLE001
            pass



