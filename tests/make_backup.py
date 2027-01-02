#!/usr/bin/env python3
"""Test helper: write a synthetic iPhone backup (plain or encrypted) in Finder/MobileSync format.

usage: make_backup.py DIR UDID [--encrypt PASSWORD] [--files N] [--unfinished] [--name NAME] [--stale N]

--stale N: N photos that "grew while the iPhone was backing them up": the manifest has the old size.

Encrypted backups follow Apple's format: a keybag whose class keys are wrapped (RFC 3394)
with a key derived from the password (PBKDF2-SHA256, then PBKDF2-SHA1), per-file keys
wrapped by class keys, AES-256-CBC file contents, and an encrypted Manifest.db.
"""
import argparse
import datetime
import hashlib
import os
import plistlib
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import uuid

OPENSSL = "/usr/bin/openssl"


def ecb_enc(k, b):
    return subprocess.run([OPENSSL, "enc", "-e", f"-aes-{len(k) * 8}-ecb", "-K", k.hex(), "-nopad"],
                          input=b, capture_output=True, check=True).stdout


def cbc_enc(k, data):  # PKCS7 padding (openssl default), zero IV
    return subprocess.run([OPENSSL, "enc", "-e", f"-aes-{len(k) * 8}-cbc", "-K", k.hex(), "-iv", "00" * 16],
                          input=data, capture_output=True, check=True).stdout


def wrap(kek, p):  # RFC 3394
    n = len(p) // 8
    a = b"\xa6" * 8
    r = [None] + [p[8 * i:8 * i + 8] for i in range(n)]
    for j in range(6):
        for i in range(1, n + 1):
            b = ecb_enc(kek, a + r[i])
            t = (n * j + i).to_bytes(8, "big")
            a = bytes(x ^ y for x, y in zip(b[:8], t))
            r[i] = b[8:]
    return a + b"".join(r[1:])


def tlv(tag, data):
    if isinstance(data, int):
        data = struct.pack(">I", data)
    return tag.encode() + struct.pack(">I", len(data)) + data


def mbfile(size, rp, prot, enc_key, when=1700000000):
    objs = ["$null", {"$class": plistlib.UID(3), "Size": size, "ProtectionClass": prot,
                      "RelativePath": plistlib.UID(2), "Mode": 33188,
                      "LastModified": when, "LastStatusChange": when + 1, "Birth": when - 1}, rp,
            {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]}]
    if enc_key:
        objs[1]["EncryptionKey"] = plistlib.UID(4)
        objs += [{"NS.data": enc_key, "$class": plistlib.UID(5)},
                 {"$classname": "NSMutableData", "$classes": ["NSMutableData", "NSData", "NSObject"]}]
    return plistlib.dumps({"$version": 100000, "$archiver": "NSKeyedArchiver",
                           "$top": {"root": plistlib.UID(1)}, "$objects": objs}, fmt=plistlib.FMT_BINARY)


def real_db(i):
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(p)
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v BLOB)")
    c.executemany("INSERT INTO t (v) VALUES (?)", [(os.urandom(100),) for _ in range(30 + i)])
    c.commit()
    c.close()
    data = open(p, "rb").read()
    os.unlink(p)
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("udid")
    ap.add_argument("--encrypt")
    ap.add_argument("--files", type=int, default=40)
    ap.add_argument("--unfinished", action="store_true")
    ap.add_argument("--stale", type=int, default=0)
    ap.add_argument("--name", default="Test iPhone")
    a = ap.parse_args()
    d = a.dir
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d)

    classkeys, kb = {}, b""
    if a.encrypt:
        salt, dpsl, iters, dpic = os.urandom(20), os.urandom(20), 10000, 1000
        pk = hashlib.pbkdf2_hmac("sha1", hashlib.pbkdf2_hmac("sha256", a.encrypt.encode(), dpsl, dpic, 32),
                                 salt, iters, 32)
        kb = (tlv("VERS", 4) + tlv("TYPE", 1) + tlv("UUID", uuid.uuid4().bytes) + tlv("HMCK", os.urandom(40))
              + tlv("WRAP", 0) + tlv("SALT", salt) + tlv("ITER", iters) + tlv("DPWT", 1) + tlv("DPIC", dpic)
              + tlv("DPSL", dpsl))
        for c in range(1, 12):
            classkeys[c] = os.urandom(32)
            kb += (tlv("UUID", uuid.uuid4().bytes) + tlv("CLAS", c) + tlv("WRAP", 2) + tlv("KTYP", 0)
                   + tlv("WPKY", wrap(pk, classkeys[c])))

    db = os.path.join(d, "Manifest.plain.db")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, "
                "file BLOB)")
    con.execute("CREATE TABLE Properties (key TEXT PRIMARY KEY, value BLOB)")
    con.execute("INSERT INTO Files VALUES (?,?,?,?,?)",
                (hashlib.sha1(b"HomeDomain-Library").hexdigest(), "HomeDomain", "Library", 2,
                 mbfile(0, "Library", 0, None)))
    for i in range(a.files):
        kind = i % 4
        rp = [f"Library/db{i}.sqlitedb", f"Library/Preferences/p{i}.plist", f"Media/DCIM/IMG_{i}.HEIC",
              f"Library/empty{i}"][kind]
        data = [real_db(i), b"bplist00" + os.urandom(300 + i),
                os.urandom(20000 + i * 1000 + (16 if i % 7 == 0 else 0)), b""][kind]
        if kind == 2 and i % 3 == 0:
            data = os.urandom(4096)  # exact multiple of 16
        dom = "CameraRollDomain" if kind == 2 else "HomeDomain"
        fid = hashlib.sha1(f"{dom}-{rp}".encode()).hexdigest()
        prot, ek, size = (i % 4) + 1, None, len(data)
        if kind == 2 and i // 4 < a.stale:
            size -= 1000
        if a.encrypt:
            fk = os.urandom(32)
            ek = struct.pack("<I", prot) + wrap(classkeys[prot], fk)
            out = cbc_enc(fk, data)
        else:
            out = data
        con.execute("INSERT INTO Files VALUES (?,?,?,?,?)", (fid, dom, rp, 1, mbfile(size, rp, prot, ek)))
        if data or a.encrypt:
            os.makedirs(os.path.join(d, fid[:2]), exist_ok=True)
            with open(os.path.join(d, fid[:2], fid), "wb") as f:
                f.write(out)
    con.commit()
    con.close()

    manifest = {"IsEncrypted": bool(a.encrypt), "Version": "10.0", "Lockdown": {"ProductVersion": "26.6.2"}}
    raw = open(db, "rb").read()
    os.unlink(db)
    if a.encrypt:
        mk = os.urandom(32)
        manifest.update(BackupKeyBag=kb, ManifestKey=struct.pack("<I", 4) + wrap(classkeys[4], mk))
        raw = cbc_enc(mk, raw)
    with open(os.path.join(d, "Manifest.db"), "wb") as f:
        f.write(raw)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
    with open(os.path.join(d, "Manifest.plist"), "wb") as f:
        plistlib.dump(manifest, f, fmt=plistlib.FMT_BINARY)
    with open(os.path.join(d, "Status.plist"), "wb") as f:
        plistlib.dump({"SnapshotState": "new" if a.unfinished else "finished", "IsFullBackup": False,
                       "Version": "3.3", "Date": now, "UUID": str(uuid.uuid4())}, f, fmt=plistlib.FMT_BINARY)
    with open(os.path.join(d, "Info.plist"), "wb") as f:
        plistlib.dump({"Device Name": a.name, "Product Type": "iPhone16,1", "Product Version": "26.6.2",
                       "Target Identifier": a.udid, "Unique Identifier": a.udid, "Last Backup Date": now}, f)


main()
