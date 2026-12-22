#!/usr/bin/env python3
"""Check an iPhone backup folder (Finder / MobileSync / idevicebackup2 format).

Used in-process by the tool through run_check(), or on its own from the repository folder.

usage: python3 -m ips.checker BACKUP_DIR [--udid UDID] [--quick] [--sample N|all] [--password-stdin]

  --quick           only check that the backup is complete (no password needed)
  --sample N|all    number of files to read/decrypt as a content test (default 100)
  --password-stdin  read the iPhone backup password from stdin (or set BACKUP_PASSWORD)

Exit status: 0 = OK (warnings possible), 1 = problems found, 2 = could not run.

Uses only the Python standard library and the system /usr/bin/openssl for AES.
Encrypted-backup format (iOS 10.2+): Manifest.plist holds a keybag whose class keys are
wrapped with a key derived from the backup password (PBKDF2-SHA256 then PBKDF2-SHA1);
Manifest.db and every file are AES-256-CBC encrypted with per-item keys wrapped (RFC 3394)
by a class key.
"""
import argparse
import contextlib
import hashlib
import os
import plistlib
import random
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time

OPENSSL = "/usr/bin/openssl"
SQLITE_MAGIC = b"SQLite format 3\x00"
REQUIRED = ("Info.plist", "Manifest.plist", "Manifest.db", "Status.plist")
DB_EXT = (".db", ".sqlite", ".sqlitedb", ".sqlite3")
PLIST_EXT = (".plist",)
EXAMPLES = 5


class Report:
    def __init__(self):
        self.fails = 0
        self.warns = 0

    @staticmethod
    def _p(tag, msg):
        print(f"  {tag:<5} {msg}", flush=True)

    def ok(self, msg):   self._p("OK", msg)
    def info(self, msg): self._p("INFO", msg)
    def warn(self, msg): self.warns += 1; self._p("WARN", msg)
    def fail(self, msg): self.fails += 1; self._p("FAIL", msg)

    def finish(self):
        if self.fails:
            print(f"RESULT: FAILED — {self.fails} problem(s), {self.warns} warning(s)")
            return 1
        print(f"RESULT: OK{f' ({self.warns} warning(s))' if self.warns else ''}")
        return 0


R = Report()
PROGRESS_SECS = None   # set by run_check(); None = read ISTASH_PROGRESS_SECS


class Progress:
    """Prints "  ...   <verb> n of total files (p%)" at most every ISTASH_PROGRESS_SECS seconds."""

    def __init__(self, total, verb):
        self.total, self.verb = total, verb
        try:
            self.every = float(PROGRESS_SECS if PROGRESS_SECS is not None
                               else os.environ.get("ISTASH_PROGRESS_SECS", "10"))
        except ValueError:
            self.every = 10.0
        self.last = time.monotonic()

    def tick(self, n):
        now = time.monotonic()
        if self.total and now - self.last >= self.every:
            self.last = now
            print(f"  ...   {self.verb} {n:,} of {self.total:,} files ({n * 100 / self.total:.1f}%)", flush=True)


# ---------------------------------------------------------------- crypto helpers
def _cipher(key, mode):
    return f"-aes-{len(key) * 8}-{mode}"


def aes_ecb_decrypt_block(key, block):
    return subprocess.run([OPENSSL, "enc", "-d", _cipher(key, "ecb"), "-K", key.hex(), "-nopad"],
                          input=block, capture_output=True, check=True).stdout


def aes_unwrap(kek, wrapped):
    """RFC 3394 AES key unwrap. Returns None if the key is wrong (integrity check fails)."""
    n = len(wrapped) // 8 - 1
    if n < 1 or len(wrapped) % 8:
        return None
    a = wrapped[:8]
    r = [None] + [wrapped[8 * i:8 * i + 8] for i in range(1, n + 1)]
    for j in range(5, -1, -1):
        for i in range(n, 0, -1):
            t = (n * j + i).to_bytes(8, "big")
            b = aes_ecb_decrypt_block(kek, bytes(x ^ y for x, y in zip(a, t)) + r[i])
            a, r[i] = b[:8], b[8:]
    return b"".join(r[1:]) if a == b"\xa6" * 8 else None


def aes_cbc_decrypt_file(key, src, dst=None):
    """AES-CBC (zero IV) decrypt src. Writes to dst if given.
    Returns (unpadded_length or None if padding is invalid, first 16 bytes)."""
    cmd = [OPENSSL, "enc", "-d", _cipher(key, "cbc"), "-K", key.hex(), "-iv", "00" * 16,
           "-nopad", "-in", src]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = open(dst, "wb") if dst else None
    total, head, tail = 0, b"", b""
    try:
        while True:
            chunk = p.stdout.read(1 << 20)
            if not chunk:
                break
            if len(head) < 16:
                head = (head + chunk)[:16]
            tail = (tail + chunk)[-16:]
            total += len(chunk)
            if out:
                out.write(chunk)
    finally:
        if out:
            out.close()
    err = p.stderr.read()
    if p.wait() != 0:
        raise RuntimeError(err.decode(errors="replace").strip() or "openssl failed")
    pad = tail[-1] if tail else 0
    if 1 <= pad <= 16 and tail.endswith(bytes([pad]) * pad):
        return total - pad, head
    return None, head


def parse_keybag(blob):
    """Returns (attributes, {protection_class: class_key_dict})."""
    attrs, classes, cur, seen_uuid = {}, {}, None, False
    i = 0
    while i + 8 <= len(blob):
        tag = blob[i:i + 4].decode("ascii", "replace")
        ln = struct.unpack(">I", blob[i + 4:i + 8])[0]
        data = blob[i + 8:i + 8 + ln]
        i += 8 + ln
        val = struct.unpack(">I", data)[0] if ln == 4 else data
        if tag == "UUID":
            if not seen_uuid:               # first UUID identifies the keybag itself
                seen_uuid = True
                attrs["UUID"] = data
                continue
            if cur and "CLAS" in cur:
                classes[cur["CLAS"] & 0xF] = cur
            cur = {"UUID": data}
        elif cur is not None and tag in ("CLAS", "WRAP", "WPKY", "KTYP", "PBKY"):
            cur[tag] = data if tag in ("WPKY", "PBKY") else val
        else:
            attrs[tag] = val
    if cur and "CLAS" in cur:
        classes[cur["CLAS"] & 0xF] = cur
    return attrs, classes


def unlock_keybag(blob, password):
    """Unwraps the class keys with the backup password. Returns classes dict or None."""
    attrs, classes = parse_keybag(blob)
    pw = password.encode()
    if "DPSL" in attrs:                     # iOS 10.2+: extra PBKDF2-SHA256 round
        pw = hashlib.pbkdf2_hmac("sha256", pw, attrs["DPSL"], attrs["DPIC"], 32)
    key = hashlib.pbkdf2_hmac("sha1", pw, attrs["SALT"], attrs["ITER"], 32)
    unlocked = 0
    for ck in classes.values():
        if "WPKY" in ck and ck.get("WRAP", 0) & 2:      # 2 = wrapped with the passcode key
            k = aes_unwrap(key, ck["WPKY"])
            if k is None:
                return None
            ck["KEY"] = k
            unlocked += 1
    return classes if unlocked else None


def file_key(classes, prot_class, wrapped_with_class):
    ck = classes.get(prot_class)
    if not ck or "KEY" not in ck:
        return None
    return aes_unwrap(ck["KEY"], wrapped_with_class)


# ---------------------------------------------------------------- manifest helpers
def file_meta(blob):
    """Decode the NSKeyedArchiver MBFile blob from Manifest.db. Returns dict."""
    p = plistlib.loads(blob)
    objs = p["$objects"]
    top = p.get("$top", {}).get("root")
    root = objs[top.data] if isinstance(top, plistlib.UID) else objs[1]
    meta = {"size": int(root.get("Size", 0) or 0), "class": root.get("ProtectionClass"), "key": None}
    ek = root.get("EncryptionKey")
    if isinstance(ek, plistlib.UID):
        ek = objs[ek.data]
    if isinstance(ek, dict):
        ek = ek.get("NS.data")
    if isinstance(ek, bytes) and len(ek) > 4:
        meta["key"] = ek
        if meta["class"] is None:
            meta["class"] = struct.unpack("<I", ek[:4])[0]
    return meta


def header_ok(path_name, head):
    """For well-known file types, check the decrypted/plain header. None = not checkable."""
    name = path_name.lower()
    if name.endswith(DB_EXT):
        return head.startswith(SQLITE_MAGIC)
    if name.endswith(PLIST_EXT):
        return head.startswith((b"bplist", b"<?xml", b"<plist"))
    return None


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def sqlite_ok(path):
    """True if the file is a healthy SQLite database (PRAGMA quick_check)."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        try:
            return con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            con.close()
    except sqlite3.DatabaseError:
        return False


def show(items, label):
    for d, rp in items[:EXAMPLES]:
        print(f"          {label}: {d}/{rp}")
    if len(items) > EXAMPLES:
        print(f"          … and {len(items) - EXAMPLES} more")


# ---------------------------------------------------------------- checks
def check(args, password):
    d = args.dir
    missing = [f for f in REQUIRED if not os.path.isfile(os.path.join(d, f))]
    if missing:
        R.fail("missing " + ", ".join(missing) + " — not a complete backup")
        return
    R.ok("Info.plist, Manifest.plist, Manifest.db, Status.plist present")
    try:
        info = plistlib.load(open(os.path.join(d, "Info.plist"), "rb"))
        status = plistlib.load(open(os.path.join(d, "Status.plist"), "rb"))
        manifest = plistlib.load(open(os.path.join(d, "Manifest.plist"), "rb"))
    except Exception as e:  # noqa: BLE001
        R.fail(f"cannot read a backup plist: {e}")
        return

    state = status.get("SnapshotState")
    if state == "finished":
        R.ok("backup completed (SnapshotState = finished)")
    else:
        R.fail(f"backup did not complete (SnapshotState = {state!r})")
    if os.path.isdir(os.path.join(d, "Snapshot")):
        R.warn("leftover Snapshot folder from an interrupted backup")

    target = info.get("Target Identifier") or info.get("Unique Identifier") or ""
    if args.udid and target and target.lower() != args.udid.lower():
        R.fail(f"backup belongs to {target}, expected {args.udid}")
    R.ok(f"device: {info.get('Device Name', '?')} ({info.get('Product Type', '?')}, "
         f"iOS {info.get('Product Version', '?')}), last backup {info.get('Last Backup Date') or status.get('Date')}")
    encrypted = bool(manifest.get("IsEncrypted"))
    R.info("encrypted by the iPhone: " + ("yes" if encrypted else
           "NO — saved passwords, Health and Wi-Fi data are not in this backup"))
    if args.quick:
        return

    # --- open Manifest.db (decrypt if needed)
    classes = None
    if encrypted:
        if password is None:
            R.info("backup password not given — skipping decryption checks "
                   "(set BACKUP_PASSWORD or enter it when asked for a full check)")
        else:
            print("  ...   deriving keys from the backup password (takes a few seconds)", flush=True)
            classes = unlock_keybag(manifest.get("BackupKeyBag", b""), password)
            if classes is None:
                R.fail("wrong backup password (cannot unlock the backup keybag)")
                return
            R.ok("backup password correct (keybag unlocked)")

    db_src = os.path.join(d, "Manifest.db")
    with open(db_src, "rb") as f:
        plain_db = f.read(16) == SQLITE_MAGIC
    tmp = None
    if plain_db:
        db_path = db_src
    elif classes is None:
        file_count = sum(len(files) for root, _, files in os.walk(d)
                         if len(os.path.basename(root)) == 2 and root != d)
        R.info(f"{file_count} data files on disk (contents not checked without the password)")
        return
    else:
        mk = manifest.get("ManifestKey", b"")
        key = file_key(classes, struct.unpack("<I", mk[:4])[0], mk[4:]) if len(mk) > 4 else None
        if key is None:
            R.fail("cannot unwrap the Manifest.db key")
            return
        tmp = tempfile.NamedTemporaryFile(prefix="manifest-", suffix=".db", delete=False)
        tmp.close()
        try:
            aes_cbc_decrypt_file(key, db_src, tmp.name)
        except RuntimeError as e:
            R.fail(f"cannot decrypt Manifest.db: {e}")
            return
        db_path = tmp.name
        with open(db_path, "rb") as f:
            if f.read(16) != SQLITE_MAGIC:
                R.fail("Manifest.db did not decrypt to a database")
                return
        R.ok("Manifest.db decrypted")

    try:
        check_manifest(args, d, db_path, classes, encrypted)
    finally:
        if tmp:
            os.unlink(tmp.name)


def check_manifest(args, d, db_path, classes, encrypted):
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        rows = con.execute("SELECT fileID, domain, relativePath, flags, file FROM Files").fetchall()
        con.close()
    except sqlite3.DatabaseError as e:
        R.fail(f"Manifest.db is damaged: {e}")
        return
    if integrity != "ok":
        R.fail(f"Manifest.db is damaged: {integrity}")
        return
    R.ok("Manifest.db integrity check passed")

    files, dirs, other = [], 0, 0
    bad_meta, missing, size_mismatch, referenced = [], [], [], set()
    total = 0
    progress = Progress(len(rows), "checked")
    for n, (fid, dom, rp, flags, blob) in enumerate(rows, 1):
        progress.tick(n)
        if flags == 2:
            dirs += 1
            continue
        if flags != 1:
            other += 1
            continue
        try:
            meta = file_meta(blob)
        except Exception:  # noqa: BLE001
            bad_meta.append((dom, rp))
            continue
        referenced.add(fid)
        total += meta["size"]
        path = os.path.join(d, fid[:2], fid)
        if not os.path.isfile(path):
            if meta["size"] > 0:
                missing.append((dom, rp))
            continue
        disk = os.path.getsize(path)
        if encrypted and meta["key"]:
            good = disk % 16 == 0 and meta["size"] <= disk <= meta["size"] + 16
        else:
            good = disk == meta["size"]
        if not good:
            size_mismatch.append((dom, rp))
        files.append((fid, dom, rp, meta, path))

    R.ok(f"manifest lists {len(files) + len(missing)} files ({human(total)}), {dirs} folders, {other} links")
    if bad_meta:
        R.warn(f"{len(bad_meta)} manifest entries could not be decoded")
        show(bad_meta, "entry")
    if missing:
        R.fail(f"{len(missing)} files listed in the manifest are missing from the backup")
        show(missing, "missing")
    else:
        R.ok("every file listed in the manifest is present")
    if size_mismatch:
        R.warn(f"{len(size_mismatch)} files have an unexpected size")
        show(size_mismatch, "size")
    else:
        R.ok("all file sizes match the manifest")

    on_disk = set()
    for sub in os.listdir(d):
        p = os.path.join(d, sub)
        if len(sub) == 2 and os.path.isdir(p):
            on_disk.update(os.listdir(p))
    extra = len(on_disk - referenced)
    if extra:
        R.info(f"{extra} files on disk are not in the manifest (harmless leftovers)")

    sample_contents(args, files, classes, encrypted)


def sample_contents(args, files, classes, encrypted):
    if not files:
        return
    if encrypted and classes is None:
        return
    if args.sample == "all":
        chosen = files
    else:
        n = min(int(args.sample), len(files))
        known = [f for f in files if header_ok(f[2] or "", b"") is not None]
        rng = random.Random()
        half = min(len(known), n // 2)
        chosen = rng.sample(known, half) if half else []
        picked = {f[0] for f in chosen}
        rest = [f for f in files if f[0] not in picked]
        chosen += rng.sample(rest, min(len(rest), n - len(chosen)))
    if not chosen:
        return
    verb = "decrypting" if encrypted else "reading"
    print(f"  ...   {verb} {len(chosen)} sample files", flush=True)
    errors, wrong_size, bad_header, bad_db, headers_ok, dbs_ok = [], [], [], [], 0, 0
    tmpdir = tempfile.mkdtemp(prefix="backup-check-")
    try:
        progress = Progress(len(chosen), "decrypted" if encrypted else "read")
        for n, (fid, dom, rp, meta, path) in enumerate(chosen, 1):
            progress.tick(n)
            is_db = (rp or "").lower().endswith(DB_EXT)
            readable = path
            try:
                if encrypted and meta["key"]:
                    key = file_key(classes, meta["class"], meta["key"][4:])
                    if key is None:
                        errors.append((dom, rp))
                        continue
                    readable = os.path.join(tmpdir, fid) if is_db else None
                    length, head = aes_cbc_decrypt_file(key, path, readable)
                    if length is None or length != meta["size"]:
                        wrong_size.append((dom, rp))
                    elif readable:
                        os.truncate(readable, length)       # drop the padding
                else:
                    with open(path, "rb") as f:
                        head = f.read(16)
            except Exception:  # noqa: BLE001
                errors.append((dom, rp))
                continue
            if meta["size"] >= 16:
                h = header_ok(rp or "", head)
                if h is True:
                    headers_ok += 1
                    if is_db and readable:                  # open the database and check it
                        if sqlite_ok(readable):
                            dbs_ok += 1
                        else:
                            bad_db.append((dom, rp))
                elif h is False:
                    bad_header.append((dom, rp))
            if readable and readable != path and os.path.exists(readable):
                os.unlink(readable)
    finally:
        for f in os.listdir(tmpdir):
            os.unlink(os.path.join(tmpdir, f))
        os.rmdir(tmpdir)
    if errors:
        R.fail(f"{len(errors)} of {len(chosen)} sample files could not be {'decrypted' if encrypted else 'read'}")
        show(errors, "error")
    if wrong_size:
        R.fail(f"{len(wrong_size)} of {len(chosen)} sample files decrypted to the wrong size")
        show(wrong_size, "size")
    if bad_header:
        R.warn(f"{len(bad_header)} sample files don't look like their file type")
        show(bad_header, "content")
    if bad_db:
        R.warn(f"{len(bad_db)} sample databases failed the SQLite integrity check "
               f"(damaged in the backup, or already damaged on the iPhone)")
        show(bad_db, "database")
    if dbs_ok:
        R.ok(f"{dbs_ok} sample databases opened and passed the SQLite integrity check")
    if not errors and not wrong_size:
        R.ok(f"{len(chosen)} sample files {'decrypted' if encrypted else 'read'} correctly"
             f"{f'; {headers_ok} databases/plists have valid headers' if headers_ok else ''}")


def run_check(directory, udid=None, quick=False, sample="100", password=None, out=None,
              progress_secs=None):
    """Check a backup folder; the report goes to `out` (default stdout).
    Returns 0 = OK, 1 = problems found, 2 = could not run."""
    global R, PROGRESS_SECS
    R = Report()
    PROGRESS_SECS = progress_secs
    args = argparse.Namespace(dir=str(directory).rstrip("/"), udid=udid, quick=quick,
                              sample=str(sample), password_stdin=False)
    if args.sample != "all" and not args.sample.isdigit():
        print("--sample must be a number or 'all'", file=sys.stderr)
        return 2
    if not os.path.isdir(args.dir):
        print(f"not a folder: {args.dir}", file=sys.stderr)
        return 2
    with contextlib.redirect_stdout(out or sys.stdout):
        print(f"Checking backup in {args.dir}")
        check(args, password or None)
        rc = R.finish()
        sys.stdout.flush()
    return rc


def main():
    ap = argparse.ArgumentParser(description="Check an iPhone backup folder.")
    ap.add_argument("dir")
    ap.add_argument("--udid")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--sample", default="100")
    ap.add_argument("--password-stdin", action="store_true")
    args = ap.parse_args()
    if args.sample != "all" and not args.sample.isdigit():
        ap.error("--sample must be a number or 'all'")
    password = os.environ.get("BACKUP_PASSWORD") or None
    if args.password_stdin:
        password = sys.stdin.read() or None
    args.dir = args.dir.rstrip("/")
    if not os.path.isdir(args.dir):
        print(f"not a folder: {args.dir}", file=sys.stderr)
        return 2
    print(f"Checking backup in {args.dir}")
    check(args, password)
    return R.finish()


if __name__ == "__main__":
    sys.exit(main())
