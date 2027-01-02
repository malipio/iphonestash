#!/usr/bin/env python3
"""Check an iPhone backup folder (Finder / MobileSync / idevicebackup2 format).

Used in-process by the tool through run_check(), or on its own from the repository folder.

usage: python3 -m ips.checker BACKUP_DIR [--udid UDID] [--depth image|index|files] [--details FILE] [--password-stdin]

  --depth image     only check that the backup is complete (no password needed)
  --depth index     also the backup password, Manifest.db, and that every listed file is there with its size
  --depth files     also decrypt (or read) every file and check every database (default)
  --details FILE    list the files that differ from the manifest there (it names personal files)
  --password-stdin  read the iPhone backup password from stdin (or set BACKUP_PASSWORD)

Exit status: 0 = OK (warnings possible), 1 = problems found, 2 = could not run.

Encrypted-backup format (iOS 10.2+): Manifest.plist holds a keybag whose class keys are
wrapped with a key derived from the backup password (PBKDF2-SHA256 then PBKDF2-SHA1);
Manifest.db and every file are AES-256-CBC encrypted with per-item keys wrapped (RFC 3394)
by a class key.

The report never names a file of the backup: names go only into the details file.
"""
import argparse
import collections
import contextlib
import hashlib
import os
import plistlib
import sqlite3
import struct
import sys
import tempfile
import time
from urllib.parse import quote

from . import crypto
from .evidence import Evidence
from .log import duration, human
from .stats import list_files

SQLITE_MAGIC = b"SQLite format 3\x00"
REQUIRED = ("Info.plist", "Manifest.plist", "Manifest.db", "Status.plist")
DB_EXT = (".db", ".sqlite", ".sqlitedb", ".sqlite3")
PLIST_EXT = (".plist",)
DEPTHS = ("image", "index", "files")
NOT_DECRYPTED = "NOT decrypted: no backup password given"


class ReportError(Exception):
    """The report can't be written. Says nothing about the backup."""

    def __init__(self, e: OSError):
        super().__init__(f"cannot write the report ({e.strerror or type(e).__name__})")


class _Output:
    """The stream for the report. An error there must not look like an error reading the backup (an OSError too)."""

    def __init__(self, out):
        self.out = out

    def write(self, text):
        try:
            return self.out.write(text)
        except OSError as e:
            raise ReportError(e) from None

    def flush(self):
        try:
            self.out.flush()
        except OSError as e:
            raise ReportError(e) from None


class Report:
    def __init__(self):
        self.fails = 0
        self.warns = 0
        self.undecrypted = False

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
        print(f"RESULT: OK{f' ({self.warns} warning(s))' if self.warns else ''}"
              f"{f', but {NOT_DECRYPTED}' if self.undecrypted else ''}")
        return 0


R = Report()
PROGRESS_SECS = None   # set by run_check(); None = read ISTASH_PROGRESS_SECS


class Progress:
    """Prints "  ...   <verb> n of total files (p%)" at most every ISTASH_PROGRESS_SECS seconds.
    With total_bytes, the percentage counts bytes, and the line also shows the speed and the time left."""

    def __init__(self, total, verb, total_bytes=0):
        self.total, self.verb, self.total_bytes = total, verb, total_bytes
        try:
            self.every = float(PROGRESS_SECS if PROGRESS_SECS is not None
                               else os.environ.get("ISTASH_PROGRESS_SECS", "10"))
        except ValueError:
            self.every = 10.0
        self.start = self.last = time.monotonic()

    def tick(self, n, done=0):
        now = time.monotonic()
        if not self.total or now - self.last < self.every:
            return
        self.last = now
        line = f"{self.verb} {n:,} of {self.total:,} files"
        if self.total_bytes:
            rate = done / max(now - self.start, 0.001)
            line += f", {human(done)} of {human(self.total_bytes)} ({done * 100 / self.total_bytes:.1f}%)"
            if rate >= 1:
                line += f" · {human(rate)}/s · about {duration((self.total_bytes - done) / rate)} left"
        else:
            line += f" ({n * 100 / self.total:.1f}%)"
        print(f"  ...   {line}", flush=True)


# ---------------------------------------------------------------- keys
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
            k = crypto.unwrap_key(key, ck["WPKY"])
            if k is None:
                return None
            ck["KEY"] = k
            unlocked += 1
    return classes if unlocked else None


def file_key(classes, prot_class, wrapped_with_class):
    ck = classes.get(prot_class)
    if not ck or "KEY" not in ck:
        return None
    return crypto.unwrap_key(ck["KEY"], wrapped_with_class)


# ---------------------------------------------------------------- manifest helpers
def file_meta(blob):
    """Decode the NSKeyedArchiver MBFile blob from Manifest.db. Returns dict (times: as stored, seconds since 1970)."""
    p = plistlib.loads(blob)
    objs = p["$objects"]
    top = p.get("$top", {}).get("root")
    root = objs[top.data] if isinstance(top, plistlib.UID) else objs[1]
    meta = {"size": int(root.get("Size", 0) or 0), "class": root.get("ProtectionClass"), "key": None,
            "modified": root.get("LastModified"), "changed": root.get("LastStatusChange"), "created": root.get("Birth")}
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


def open_db(path):
    return sqlite3.connect(f"file:{quote(path)}?mode=ro&immutable=1", uri=True)


def sqlite_ok(path):
    """True if the file is a healthy SQLite database (PRAGMA quick_check)."""
    try:
        with contextlib.closing(open_db(path)) as con:
            return con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:
        return False


# ---------------------------------------------------------------- checks
class Checker:
    """One check of one backup folder.

    alive(error): called often, and with error=True when something could not be read. It may raise, to stop a
    check whose disk is full or whose connection to Drive is gone: then the errors say nothing about the backup.
    """

    def __init__(self, folder, udid, depth, password, alive=None):
        self.dir, self.udid, self.depth, self.password = folder, udid, depth, password
        self.alive = alive or (lambda error=False: None)
        self.evidence = Evidence()
        self.encrypted, self.classes, self.tmp = False, None, ""

    def run(self):
        try:
            tmp = tempfile.TemporaryDirectory(prefix="backup-check-")
        except OSError as e:
            raise crypto.TempFileError(e) from None
        with tmp as self.tmp:
            try:
                self.check()
            except OSError as e:                        # not str(e): it may name a file of the backup
                self.alive(True)
                R.fail(f"cannot read the backup: {e.strerror or type(e).__name__}")

    def check(self):
        d = self.dir
        missing = [f for f in REQUIRED if not os.path.isfile(os.path.join(d, f))]
        if missing:
            R.fail("missing " + ", ".join(missing) + " — not a complete backup")
            return
        R.ok("Info.plist, Manifest.plist, Manifest.db, Status.plist present")
        plists = []
        for name in ("Info.plist", "Status.plist", "Manifest.plist"):
            try:
                with open(os.path.join(d, name), "rb") as f:
                    plists.append(plistlib.load(f))
            except OSError:
                raise
            except Exception as e:  # noqa: BLE001
                R.fail(f"cannot read a backup plist: {e}")
                return
        info, status, manifest = plists

        state = status.get("SnapshotState")
        if state == "finished":
            R.ok("backup completed (SnapshotState = finished)")
        else:
            R.fail(f"backup did not complete (SnapshotState = {state!r})")
        if os.path.isdir(os.path.join(d, "Snapshot")):
            R.warn("leftover Snapshot folder from an interrupted backup")

        target = info.get("Target Identifier") or info.get("Unique Identifier") or ""
        if self.udid and target and target.lower() != self.udid.lower():
            R.fail(f"backup belongs to {target}, expected {self.udid}")
        R.ok(f"device: {info.get('Device Name', '?')} ({info.get('Product Type', '?')}, "
             f"iOS {info.get('Product Version', '?')}), last backup "
             f"{info.get('Last Backup Date') or status.get('Date')}")
        self.encrypted = bool(manifest.get("IsEncrypted"))
        R.info("encrypted by the iPhone: " + ("yes" if self.encrypted else
               "NO — saved passwords, Health and Wi-Fi data are not in this backup"))
        if self.depth == "image":
            return

        # --- open Manifest.db (decrypt if needed)
        if self.encrypted and self.password is None:
            R.undecrypted = True
            R.info("backup password not given — skipping decryption checks "
                   "(set BACKUP_PASSWORD or enter it when asked for a full check)")
        elif self.encrypted:
            print("  ...   deriving keys from the backup password (takes a few seconds)", flush=True)
            self.classes = unlock_keybag(manifest.get("BackupKeyBag", b""), self.password)
            if self.classes is None:
                R.fail("wrong backup password (cannot unlock the backup keybag)")
                return
            R.ok("backup password correct (keybag unlocked)")

        db = os.path.join(d, "Manifest.db")
        with open(db, "rb") as f:
            plain_db = f.read(16) == SQLITE_MAGIC
        if not plain_db and self.classes is None:
            count = sum(len(files) for root, _, files in os.walk(d)
                        if len(os.path.basename(root)) == 2 and root != d)
            R.info(f"{count} data files on disk (contents not checked without the password)")
            return
        if not plain_db:
            mk = manifest.get("ManifestKey", b"")
            key = file_key(self.classes, struct.unpack("<I", mk[:4])[0], mk[4:]) if len(mk) > 4 else None
            if key is None:
                R.fail("cannot unwrap the Manifest.db key")
                return
            src, db = db, os.path.join(self.tmp, "manifest.db")
            try:
                head = crypto.decrypt_file(key, src, db, lambda n: self.alive()).head
            except crypto.CryptoError as e:
                R.fail(f"cannot decrypt Manifest.db: {e}")
                return
            if head != SQLITE_MAGIC:
                R.fail("Manifest.db did not decrypt to a database")
                return
            R.ok("Manifest.db decrypted")
        files = self.check_manifest(db)
        if self.depth == "files" and files and not R.undecrypted:
            self.check_contents(files)

    def check_manifest(self, db):
        """Manifest.db itself, and every file it lists: present, with the expected size.
        Returns the files that are there, or None: [(inode, fileID, relative path, metadata, size on disk)]."""
        try:
            with contextlib.closing(open_db(db)) as con:
                integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
                rows = con.execute("SELECT fileID, domain, relativePath, flags, file FROM Files").fetchall()
        except sqlite3.DatabaseError as e:
            self.alive(True)
            # sqlite3 quotes text that it can't decode: it may be a file name
            R.fail(f"Manifest.db is damaged: {'text that is not valid UTF-8' if 'decode' in str(e) else e}")
            return None
        if integrity != "ok":
            R.fail(f"Manifest.db is damaged: {integrity}")
            return None
        R.ok("Manifest.db integrity check passed")

        on_disk = list_files(self.dir)
        files, dirs, other, total, referenced = [], 0, 0, 0, set()
        bad_meta = missing = size_mismatch = 0
        progress = Progress(len(rows), "checked")
        for n, (fid, dom, rp, flags, blob) in enumerate(rows, 1):
            progress.tick(n)
            self.alive()
            if flags == 2:
                dirs += 1
                continue
            if flags != 1:
                other += 1
                continue
            try:
                meta = file_meta(blob)
            except Exception:  # noqa: BLE001
                bad_meta += 1
                self.evidence.add("manifest entry", fid, dom, rp)
                continue
            rel = f"{fid[:2]}/{fid}"
            referenced.add(rel)
            total += meta["size"]
            if rel not in on_disk:
                if meta["size"] > 0:
                    missing += 1
                    self.evidence.add("missing", fid, dom, rp, meta)
                continue
            disk, inode, _ = on_disk[rel]
            if self.encrypted and meta["key"]:
                good = disk % 16 == 0 and meta["size"] <= disk <= meta["size"] + 16
            else:
                good = disk == meta["size"]
            if not good:
                size_mismatch += 1
                self.evidence.add("size on disk", fid, dom, rp, meta, disk, os.path.join(self.dir, rel))
            files.append((inode, fid, dom, rp, meta, disk))

        R.ok(f"manifest lists {len(files) + missing} files ({human(total)}), {dirs} folders, {other} links")
        if bad_meta:
            R.warn(f"{bad_meta} manifest entries could not be decoded")
        if missing:
            R.fail(f"{missing} files listed in the manifest are missing from the backup")
        else:
            R.ok("every file listed in the manifest is present")
        if size_mismatch:
            R.warn(f"{size_mismatch} files have an unexpected size")
        else:
            R.ok("all file sizes match the manifest")
        extra = sum(1 for p in on_disk if p[2:3] == "/" and p not in referenced)
        if extra:
            R.info(f"{extra} files on disk are not in the manifest (harmless leftovers)")
        return files

    def check_contents(self, files):
        """Decrypt (or read) every file, and check every database.

        In inode order, which should be close to the order the files were written in: over a stream, the
        manifest's random order would fetch the same parts of the image again and again."""
        files.sort(key=lambda f: f[0])
        verb = "decrypted" if self.encrypted else "read"
        print(f"  ...   {'decrypting' if self.encrypted else 'reading'} {len(files)} files", flush=True)
        progress = Progress(len(files), verb, sum(f[-1] for f in files))
        n = collections.Counter()

        def tick(size):
            n["bytes"] += size
            progress.tick(n["files"], n["bytes"])
            self.alive()

        again = []              # files to read once more: the connection may have been gone only for a moment
        for f in files:
            n["files"] += 1
            tick(0)
            self.check_file(f, n, tick, again)
        for f in again:
            self.check_file(f, n, tick)
        if n["errors"]:
            R.fail(f"{n['errors']} of {len(files)} files could not be {verb}")
        if n["wrong size"]:
            R.fail(f"{n['wrong size']} of {len(files)} files decrypted to the wrong size")
        if n["bad header"]:
            R.warn(f"{n['bad header']} files don't look like their file type")
        if n["bad database"]:
            R.warn(f"{n['bad database']} databases failed the SQLite integrity check "
                   f"(damaged in the backup, or already damaged on the iPhone)")
        if n["databases"]:
            R.ok(f"{n['databases']} databases opened and passed the SQLite integrity check")
        if not n["errors"] and not n["wrong size"]:
            headers = f"; {n['headers']} databases/plists have valid headers" if n["headers"] else ""
            R.ok(f"{len(files)} files {verb} correctly{headers}")

    def check_file(self, file, n, tick, again=None):
        """Decrypt or read one file; count the result in n, and record the evidence if it differs.
        again: list that gets the file if it can't be read, instead of counting it as an error."""
        _, fid, dom, rp, meta, disk = file
        path = os.path.join(self.dir, fid[:2], fid)
        is_db = (rp or "").lower().endswith(DB_EXT)
        readable, before = path, n["bytes"]

        def differs(counter, what, **found):
            n[counter] += 1
            self.evidence.add(what, fid, dom, rp, meta, disk, path, **found)

        try:
            if self.encrypted and meta["key"]:
                key = file_key(self.classes, meta["class"], meta["key"][4:])
                if key is None:
                    differs("errors", "file key")
                    return
                readable = os.path.join(self.tmp, fid) if is_db else None
                res = crypto.decrypt_file(key, path, readable, tick)
                head = res.head
                found = {"decrypted": res.raw if res.length is None else res.length,
                         "padding": "invalid" if res.length is None else "valid"}
                self.evidence.note(fid, **found)            # its size on disk may already differ
                if res.length is None or res.length != meta["size"]:
                    differs("wrong size", "decrypted size", **found)
                elif readable:
                    os.truncate(readable, res.length)       # drop the padding
            else:
                head = self.read_file(path, tick)
            if meta["size"] < 16:
                return
            h = header_ok(rp or "", head)
            if h is False:
                differs("bad header", "file type")
            elif h:
                n["headers"] += 1
                if is_db and sqlite_ok(readable):           # open the database and check it
                    n["databases"] += 1
                elif is_db:
                    self.alive(True)
                    differs("bad database", "database")
        except crypto.CryptoError:
            differs("errors", "not decryptable")
        except OSError:
            self.alive(True)
            if again is None:
                differs("errors", "unreadable")
            else:
                n["bytes"] = before
                again.append(file)
        finally:
            if readable and readable != path:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(readable)

    @staticmethod
    def read_file(path, tick):
        """Read the whole file. Returns its first 16 bytes."""
        head = b""
        with open(path, "rb") as f:
            while chunk := f.read(crypto.CHUNK):
                head = head or chunk[:16]
                tick(len(chunk))
        return head


def run_check(directory, udid=None, depth="files", password=None, out=None, progress_secs=None, details=None,
              alive=None):
    """Check a backup folder; the report goes to `out` (default stdout). Returns 0 = OK, 1 = problems found,
    2 = could not run. details: file for the names of the files that differ. alive: see Checker.
    Raises crypto.TempFileError or ReportError if the disk is too full to check the backup."""
    global R, PROGRESS_SECS
    R = Report()
    PROGRESS_SECS = progress_secs
    directory = str(directory).rstrip("/")
    if not os.path.isdir(directory):
        print(f"not a folder: {directory}", file=sys.stderr)
        return 2
    with contextlib.redirect_stdout(_Output(out or sys.stdout)):
        print(f"Checking backup in {directory}")
        c = Checker(directory, udid, depth, password or None, alive)
        try:
            c.run()
        finally:                                        # also what was found before the check was stopped
            c.evidence.report(R, details)
        rc = R.finish()
        sys.stdout.flush()
    return rc


def main():
    ap = argparse.ArgumentParser(description="Check an iPhone backup folder.")
    ap.add_argument("dir")
    ap.add_argument("--udid")
    ap.add_argument("--depth", choices=DEPTHS, default="files")
    ap.add_argument("--details")
    ap.add_argument("--password-stdin", action="store_true")
    args = ap.parse_args()
    password = os.environ.get("BACKUP_PASSWORD") or None
    if args.password_stdin:
        password = sys.stdin.read() or None
    try:
        return run_check(args.dir, args.udid, args.depth, password, details=args.details)
    except (crypto.TempFileError, ReportError) as e:
        print(f"could not check the backup: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
