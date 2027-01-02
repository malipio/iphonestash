"""Integration tests: the real tool against fake iPhone tools, real disk images and a local rclone
remote standing in for Google Drive (see conftest.py). macOS only; about 3 minutes in all.

Run: uv run pytest -m integration            (or: uv run pytest tests/test_integration.py -k names)
"""
import gzip
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time

import pytest

from conftest import TOOL, U, file_id, label, make_backup, real_rclone, same_tree
from ips import __version__, stats

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS (hdiutil, fsck_hfs, ditto)"),
    pytest.mark.skipif(real_rclone() is None, reason="needs rclone (brew install rclone)"),
]

ENC = "S3cret pass"


def damage(path, offset, size):
    """Overwrite `size` bytes at `offset` with random data, without truncating the file."""
    with open(path, "r+b") as f:
        f.seek(offset)
        f.write(os.urandom(size))


# ------------------------------------------------------------------ backup
def first_lines(world, pattern):
    return [p.read_text(errors="replace").split("\n", 1)[0] for p in world.logs.glob(pattern)]


def test_first_and_incremental_backup(world):
    r = world.run("backup")
    assert f"  iphonestash {__version__} (Python " in r.out, "version shown at the start of the run"
    assert [x.startswith(f"iphonestash {__version__} (") for x in first_lines(world, "*.log")] == [True], \
        "version on the first line of the backup log"
    assert world.folders() == [label("Test iPhone")], "uploaded under a readable name"
    assert "all done" in r and world.clean() and world.same_as_phone()
    r = world.run("backup")
    assert "Incremental backup mode" in r, "second backup is incremental"
    assert world.clean() and world.same_as_phone()


def test_failure_on_the_phone_leaves_drive_unchanged(world):
    world.run("backup")
    before = world.snap()
    world.run("backup", FAKE_FAIL="1")
    assert world.snap() == before and world.clean()


def test_interrupted_upload_then_resume(world):
    world.run("backup")
    world.run("backup", FAKE_UPLOAD_FAIL="1")
    assert (world.stage / U / "pending-upload").is_file(), "local copy and marker kept"
    assert (world.stage / U / "pending-bands").is_dir(), "streamed: the changed bands are kept"
    assert not (world.stage / U / "stream-cache").exists(), "the stream cache is gone"
    assert (world.drive / f"{U}.incomplete").exists()
    r = world.run("mount", U)
    assert "upload is pending" in r, "mount refused while an upload is pending"
    assert str(world.work) not in subprocess.run(["mount"], capture_output=True, text=True).stdout
    world.run("resume")
    assert not (world.drive / f"{U}.incomplete").exists(), "resume finishes the upload"
    assert world.clean() and world.same_as_phone()


def test_streamed_backup_uploads_only_changed_bands(world):
    world.run("backup")
    before = world.band_times()
    r = world.run("backup")
    assert "streaming" in r and "downloading" not in r, r.out
    after = world.band_times()
    unchanged = [b for b in before if after.get(b) == before[b]]
    assert unchanged and len(after) > len(unchanged), "some bands rewritten, the rest left alone"
    assert not list(world.drive.rglob("._*")) and not list(world.drive.rglob(".DS_Store")), "no macOS litter"
    assert world.clean() and not world.leftover_processes() and world.same_as_phone()


def test_download_mode_still_works(world):
    world.run("backup")
    r = world.run("backup", ISTASH_MODE="download")
    assert "downloading" in r and "compacting" in r and "streaming" not in r, r.out
    assert world.clean() and world.same_as_phone()
    assert "ISTASH_MODE must be" in world.run("backup", ISTASH_MODE="fast")


def test_streamed_out_of_disk_space_stops_cleanly(world):
    world.run("backup")
    before = world.snap()
    r = world.run("backup", ISTASH_STREAM_RESERVE="100000T")
    assert r.rc != 0 and "ISTASH_STREAM_RESERVE" in r and world.snap() == before, "refused before starting"
    # ISTASH_FORCE skips the check before the run, so the watcher stops it while the backup runs
    r = world.run("backup", ISTASH_STREAM_RESERVE="100000T", ISTASH_FORCE="1", FAKE_SLEEP="6")
    assert r.rc != 0 and "out of disk space" in r, r.out
    assert world.snap() == before, "Drive unchanged"
    assert world.clean() and not world.leftover_processes(), "mount, rclone and cache gone"
    r = world.run("backup")
    assert "all done" in r and world.clean() and world.same_as_phone(), "next run works normally"


def test_streamed_hard_kill_leaves_drive_unchanged(world):
    world.run("backup")
    before = world.snap()
    world.interrupt("backup", after=4, sig=signal.SIGKILL, FAKE_SLEEP="8")
    assert world.snap() == before, "Drive unchanged after kill -9"
    assert "nfsmount" in world.leftover_processes(), "test setup: the orphaned rclone is still running"
    r = world.run("unmount", U)
    assert world.snap() == before, "unmount after a crash doesn't delete anything on Drive"
    assert world.clean() and not world.leftover_processes(), r.out
    world.interrupt("backup", after=4, sig=signal.SIGKILL, FAKE_SLEEP="8")
    r = world.run("backup")
    assert "left by an earlier run" in r and "all done" in r, r.out
    assert world.clean() and not world.leftover_processes() and world.same_as_phone()


def test_incomplete_marker_from_another_mac_refused(world):
    world.run("backup")
    (world.drive / f"{U}.incomplete").touch()
    r = world.run("backup")
    assert "marked incomplete" in r and world.clean()


def test_ctrl_c_during_backup(world):
    world.run("backup")
    before = world.snap()
    r = world.interrupt("backup", after=3, FAKE_SLEEP="5")
    assert r.rc == 130, r.out
    assert world.snap() == before, "Drive unchanged"
    assert world.clean(), "unmounted, local copy deleted"
    world.run("backup")
    assert world.clean() and world.same_as_phone(), "backup after Ctrl-C works"


def test_locks(world):
    lock = world.stage / f"{U}.lock"
    lock.mkdir()
    (lock / "pid").write_text("1\n")                # launchd: always running
    assert "busy" in world.run("backup"), "lock held by a running process: refused"
    (lock / "pid").write_text("999999\n")
    r = world.run("backup")
    assert "all done" in r and world.clean(), "stale lock taken over"


# ------------------------------------------------------------------ statistics and file history
def histories(world):
    """The file histories in the backup on the fake Drive, oldest first: [(first line, {id: (old, new)})]."""
    world.run("mount", U)
    try:
        found = []
        for p in sorted((world.stage / U / "mnt" / stats.HISTORY_DIR).glob("*.jsonl.gz")):
            head, *rows = [json.loads(x) for x in gzip.decompress(p.read_bytes()).splitlines()]
            found.append((head, {r["id"]: (r["old"], r["new"]) for r in rows}))
        return found
    finally:
        world.run("unmount", U)


def totals(world):
    return [json.loads(x) for x in (world.logs / "stats.jsonl").read_text().splitlines()]


def sizes(folder):
    return {p.name: p.stat().st_size for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("mode", ["stream", "download"])
def test_history_and_totals(world, mode):
    r = world.run("backup")
    first = sizes(world.ref / U)
    r2 = world.run("backup", ISTASH_MODE=mode, FAKE_CHANGE="1")
    assert "all done" in r2 and "WARNING: could not" not in r.out + r2.out, r2.out
    assert len(re.findall(r"listed \d+ files of the backup in \d+\.\ds", r2.out)) == 2, "both listings are timed"
    assert ("fetched" in r2) == (mode == "stream")

    replaced, deleted, new = (file_id(f"CameraRollDomain-Media/DCIM/{n}.HEIC") for n in ("IMG_2", "IMG_6", "NEW"))
    (head1, files1), (head2, files2) = histories(world)
    assert head1 == {"format": 1, "version": __version__, "kind": "first", "band_bytes": 8 << 20}
    assert head2 == {**head1, "kind": mode}
    assert files1 == {i: (None, n) for i, n in first.items()}, "first backup: every file is new"
    assert files2 == {replaced: (first[replaced], first[replaced]), deleted: (first[deleted], None),
                      new: (None, 12345), "Status.plist": (first["Status.plist"],) * 2}

    t1, t2 = totals(world)
    assert (t1["kind"], t2["kind"]) == ("first", mode) and t1["udid"] == t2["udid"] == U
    assert (t1["files_received"], t1["bytes_received"]) == (len(first), sum(first.values()))
    assert (t2["files_received"], t2["bytes_received"]) == (3, 12345 + first[replaced] + first["Status.plist"])
    assert t1["bands_new"] and not t1["bands_rewritten"] and t1["upload_bytes"] == t1["image_bytes"]
    assert t2["bands_rewritten"] and set(t2["bands_rewritten"]) <= set(t1["bands_new"])
    assert not set(t2["bands_new"]) & set(t1["bands_new"])
    assert 0 < t2["upload_bytes"] <= t2["image_bytes"] and t2["used_bytes"] > 0 and t2["gaps_reserved"] == 0
    on_drive = world.drive / label("Test iPhone")
    assert t2["image_bytes"] == sum(p.stat().st_size for p in on_drive.rglob("*") if p.is_file())
    if mode == "stream":                                # compacting may drop bands in download mode
        assert set(t1["bands_new"] + t2["bands_new"]) == {int(b, 16) for b in world.band_times()}

    ids = [i for i in {**files1, **files2} if re.fullmatch("[0-9a-f]{40}", i)]
    text = r.out + r2.out + "".join(p.read_text(errors="replace") for p in world.logs.iterdir())
    assert ids and not [i for i in ids if i in text], "no file ID outside the encrypted image"
    assert world.clean()


def test_history_or_totals_not_writable(world):
    r = world.run("backup", FAKE_BLOCK_HISTORY="1")
    assert "could not write the file history (" in r and "all done" in r and world.clean(), r.out
    assert len(totals(world)) == 1, "the totals are still written"
    (world.logs / "stats.jsonl").unlink()
    (world.logs / "stats.jsonl").mkdir()
    r = world.run("backup")
    assert "could not write the run statistics (" in r and "all done" in r, r.out
    assert world.clean() and world.same_as_phone()


def test_failed_runs_leave_no_history(world):
    world.run("backup")
    world.run("backup", FAKE_FAIL="1")
    world.run("backup", FAKE_UNFINISHED="1")            # fails its check, after its history was written
    assert len(histories(world)) == 1 and len(totals(world)) == 1 and world.clean()


def test_listing_keeps_access_times(tmp_path):
    """Otherwise listing a backup would change bands of the image."""
    img, mnt = tmp_path / "t.dmg", tmp_path / "mnt"
    subprocess.run(["hdiutil", "create", "-size", "10m", "-fs", "HFS+", "-volname", "t", img], check=True,
                   capture_output=True)
    subprocess.run(["hdiutil", "attach", "-nobrowse", "-mountpoint", mnt, img], check=True, capture_output=True)
    try:
        (mnt / "u" / "ab").mkdir(parents=True)
        (mnt / "u" / "ab" / "x").write_bytes(b"123")
        os.utime(mnt / "u" / "ab", (1e9, 1e9))
        files = stats.list_files(str(mnt / "u"))
        assert {p: v[0] for p, v in files.items()} == {"ab/x": 3}
        assert (mnt / "u" / "ab").stat().st_atime == 1e9
    finally:
        subprocess.run(["hdiutil", "detach", "-force", mnt], capture_output=True)


# ------------------------------------------------------------------ import
@pytest.fixture
def finder_backup(world):
    return make_backup(world.work / "finder" / U, "--encrypt", "pw123", "--files", "20", "--name", "Finder iPhone")


def tree_hash(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_import_refusals(world, finder_backup):
    (finder_backup / "Snapshot").mkdir()
    r = world.run("import", str(finder_backup))
    (finder_backup / "Snapshot").rmdir()
    assert "unfinished" in r and world.folders() == [], "unfinished Finder backup refused"
    assert "Full Disk Access" in world.run("import", str(world.work / "nope")), "unreadable folder: clear error"


def test_import_then_backup_continues(world, finder_backup):
    src = tree_hash(finder_backup)
    world.run("import", str(finder_backup))
    assert world.folders() == [label("Finder iPhone")] and world.clean(), "imported under a readable name"
    assert tree_hash(finder_backup) == src, "Finder backup unchanged"
    assert "REPLACE" in world.run("import", str(finder_backup)), "second import refused (would replace)"
    world.run("mount", "Finder")
    assert same_tree(finder_backup, world.stage / U / "mnt" / U), "image holds exactly the Finder backup"
    world.run("unmount", "Finder")
    r = world.run("backup")
    assert "Incremental backup mode" in r, "next backup continues incrementally"
    assert [t["kind"] for t in totals(world)] == ["import", "stream"]
    assert totals(world)[0]["files_received"] == len(src)
    assert [head["kind"] for head, _ in histories(world)] == ["stream"], "import starts an empty history"
    assert world.folders() == [label("Test iPhone")], "folder takes the phone's name"
    assert world.clean() and world.same_as_phone()


# ------------------------------------------------------------------ verify
def reports(world, suffix=".log"):
    return sorted(p for p in world.logs.glob(f"*-verify-*{suffix}") if not p.name.endswith(".log.fsck"))


STEPS = {  # what each depth does beyond the level before it
    "image": ["file system OK", "backup completed (SnapshotState = finished)", "device: Test iPhone"],
    "index": ["backup password correct", "Manifest.db integrity check passed", "all file sizes match the manifest"],
    "files": ["files decrypted correctly", "databases opened and passed the SQLite integrity check"],
    "full": ["bands match ("],
}


def check_depth(r, depth):
    done = list(STEPS)[:list(STEPS).index(depth) + 1]
    assert r.rc == 0, r.out
    for level, texts in STEPS.items():
        for text in texts:
            assert (text in r) == (level in done), f"--depth {depth}: {text!r}\n{r.out}"


def test_checks_before_upload_and_verify(world):
    r = world.run("backup", FAKE_ENC=ENC)
    assert "[3/5] checking the new backup" in r and "[4/5] compacting and checking the image" in r
    assert "file system check failed" not in r and "all done" in r and world.clean()
    before = world.snap()

    r = world.run("verify", BACKUP_PASSWORD=ENC)
    check_depth(r, "full")
    vl = first_lines(world, "*-verify-*.log")
    assert vl and all(x.startswith(f"iphonestash {__version__} (") for x in vl), \
        "version on the first line of the verify report"
    assert "verification passed" in r and "all 1 backup(s) verified" in r and "downloading" not in r
    assert re.search(r"read [0-9.]+ [KM]B from Drive in .*; the image has [0-9.]+ MB", r.out), r.out
    text = reports(world)[0].read_text()
    for s in ("[1/4] image", "files decrypted correctly", "bands match", "from Drive in", "verification passed"):
        assert s in text, "the report has all steps and the result"
    assert not reports(world, ".details.tsv"), "nothing differs: no list of files"
    assert world.clean() and not world.leftover_processes()

    r = world.run("verify", BACKUP_PASSWORD="wrong")
    assert r.rc != 0 and "wrong backup password" in r and "bands — NOT checked" in r and world.clean()
    assert world.snap() == before, "verify changes nothing on Drive"

    r = world.run("backup", FAKE_ENC=ENC, FAKE_UNFINISHED="1")
    assert "NOT uploaded" in r and world.snap() == before and world.clean(), "unfinished backup is NOT uploaded"

    bands = world.drive / label("Test iPhone") / "bands"
    for band in sorted(bands.iterdir())[:3]:
        damage(band, 1 << 20, 2 << 20)
    r = world.run("verify", U, BACKUP_PASSWORD=ENC)
    assert r.rc != 0 and "FAILED" in r and world.clean(), "damaged image on Drive: verify fails"


def test_verify_depths(world):
    world.run("backup", FAKE_ENC=ENC)
    for depth in ("image", "index", "files"):
        r = world.run("verify", "--depth", depth, BACKUP_PASSWORD=ENC)
        check_depth(r, depth)
        assert f"verification passed (--depth {depth})" in r and "NOT decrypted" not in r and world.clean()
    check_depth(world.run("verify", ISTASH_VERIFY_DEPTH="index", BACKUP_PASSWORD=ENC), "index")

    for depth in ("index", "full"):
        r = world.run("verify", "--depth", depth)
        assert r.rc == 0 and "decryption checks skipped" in r and world.clean(), "without password: passes"
        assert "but NOT decrypted: no backup password given" in r and "1 of them NOT decrypted" in r
        assert ("bands match" in r) == (depth == "full")
    r = world.run("verify", "--depth", "image")
    assert r.rc == 0 and "NOT decrypted" not in r and "password" not in r, "--depth image needs no password"

    assert "--depth needs one of" in world.run("verify", "--depth", "deep")
    r = world.run("verify", "--sample", "all")
    assert r.rc != 0 and "--depth" in r
    assert "ISTASH_VERIFY_DEPTH must be one of" in world.run("list", ISTASH_VERIFY_DEPTH="deep")


def test_verify_bands(world):
    world.run("backup")
    before = world.snap()
    r = world.run("verify", FAKE_BAD_MD5="bands/0")
    assert r.rc != 0 and "FAIL  bands/0: differs from the MD5" in r and "verification FAILED" in r and world.clean()
    assert "bands/0" in reports(world)[-1].read_text()
    r = world.run("verify", FAKE_LOST_BAND="bands/0")
    assert r.rc != 0 and "FAIL  bands/0: missing, or could not be read" in r and world.clean()
    r = world.run("verify", FAKE_NO_MD5="1")
    assert r.rc != 0 and "use --depth files" in r and "[1/" not in r and world.clean(), "said before the long checks"
    assert world.run("verify", "--depth", "files", FAKE_NO_MD5="1").rc == 0
    r = world.interrupt("verify", at="[4/4]", after=1, FAKE_MD5_SLEEP="20")
    assert r.rc == 130 and world.clean() and not world.leftover_processes(), r.out
    assert world.snap() == before


def test_verify_stopped(world):
    """Ctrl-C, low disk, kill -9: Drive unchanged, nothing left behind, the next run works."""
    world.run("backup")
    before = world.snap()
    r = world.interrupt("verify", at="[1/4]")
    assert r.rc == 130 and "report saved to" in r, r.out
    assert world.clean() and not world.leftover_processes()
    assert "STOPPED" in reports(world)[0].read_text(), "the report says it isn't finished"

    r = world.run("verify", ISTASH_STREAM_RESERVE="100000T")
    assert r.rc != 0 and "ISTASH_STREAM_RESERVE" in r and "[1/4]" not in r and world.clean(), "refused before starting"
    r = world.run("verify", ISTASH_STREAM_RESERVE="100000T", ISTASH_FORCE="1")
    assert r.rc != 0 and "out of disk space" in r and "FAILED verification" in r, r.out
    assert "verification FAILED" not in r and world.clean() and not world.leftover_processes()

    world.interrupt("verify", at="[1/4]", after=0.5, sig=signal.SIGKILL)
    assert "nfsmount" in world.leftover_processes(), "test setup: the orphaned rclone is still running"
    r = world.run("verify")
    assert "left by an earlier run" in r and r.rc == 0, r.out
    assert world.clean() and not world.leftover_processes() and world.snap() == before


def test_verify_connection_lost(world):
    """rclone dies during the check: an error about the connection, not a damaged backup."""
    world.run("backup")
    before = world.snap()
    p = subprocess.Popen([str(TOOL), "verify"], env={**world.env}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    out = ""
    for line in p.stdout:
        out += line
        if "[1/4]" in line:
            subprocess.run(["pkill", "-9", "-f", f"rclone nfsmount.*{world.work}/"])
    assert p.wait() == 1 and "connection to Drive was lost" in out and "verification FAILED" not in out, out
    assert world.clean() and not world.leftover_processes() and world.snap() == before


def test_verify_changed_on_drive(world):
    """Another Mac updates the backup during the check: not a damaged backup."""
    world.run("backup")
    p = subprocess.Popen([str(TOOL), "verify"], env={**world.env, "FAKE_MD5_SLEEP": "3"}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    out = ""
    for line in p.stdout:
        out += line
        if "[4/4]" in line:
            time.sleep(1)
            damage(world.drive / label("Test iPhone") / "bands" / "0", 4096, 64)
    assert p.wait() == 1 and "changed during this check" in out and "verification FAILED" not in out, out
    assert world.clean() and not world.leftover_processes()


def test_verify_download_mode(world):
    world.run("backup", FAKE_ENC=ENC)
    for depth, last in (("index", "all file sizes match"), ("full", "files decrypted correctly")):
        r = world.run("verify", "--depth", depth, BACKUP_PASSWORD=ENC, ISTASH_MODE="download")
        assert r.rc == 0 and "downloading" in r and "streaming" not in r and last in r and world.clean(), r.out
    world.run("verify", ISTASH_MODE="download", ISTASH_KEEP_LOCAL="1", BACKUP_PASSWORD=ENC)
    img = world.stage / U / "backup.sparsebundle"
    assert img.is_dir(), "test setup: a kept local image"
    r = world.run("verify", ISTASH_KEEP_LOCAL="1", BACKUP_PASSWORD="wrong")
    assert r.rc != 0 and img.is_dir() and not (world.stage / U / "stream-cache").exists(), "a kept image survives"
    r = world.interrupt("verify", at="[1/4]", ISTASH_KEEP_LOCAL="1")
    assert r.rc == 130 and img.is_dir() and not (world.stage / U / "stream-cache").exists(), r.out


def test_verify_local(world):
    world.run("backup", FAKE_NAME="Alex")
    d = make_backup(world.work / "Alex", "--encrypt", ENC, "--stale", "2")
    _in(d, "CameraRollDomain-Media/DCIM/IMG_14.HEIC").unlink()
    _in(d, "HomeDomain-Library/Preferences/p1.plist").write_bytes(b"x" * 33)
    r = world.run("verify", "--local", str(d), BACKUP_PASSWORD=ENC, ISTASH_REMOTE="nosuchremote")
    assert r.rc != 0 and "verification FAILED" in r and "streaming" not in r, r.out
    for text in ("2 of 39 files decrypted to the wrong size", "1 files listed in the manifest are missing",
                 "4 files differ from the manifest", "1 of 39 files could not be decrypted",
                 "2  size on disk + decrypted size · CameraRollDomain · .heic · larger · padding valid",
                 "1  missing · CameraRollDomain · .heic · ? · padding unknown",
                 "1  size on disk + not decryptable · HomeDomain · .plist · smaller · padding unknown"):
        assert text in r, f"{text}\n{r.out}"
    text = reports(world)[0].read_text()
    assert "verification FAILED" in text
    for name in ("IMG_", "DCIM", "Preferences", "p1.plist"):
        assert name not in r and name not in text, "file names only in the details"

    details = reports(world, ".details.tsv")
    assert len(details) == 1 and details[0].stat().st_mode & 0o777 == 0o600
    head, *rows = [x.split("\t") for x in details[0].read_text().splitlines()]
    rows = {r["path"]: r for r in (dict(zip(head, x)) for x in rows)}
    assert sorted(rows) == ["Library/Preferences/p1.plist", *(f"Media/DCIM/IMG_{i}.HEIC" for i in (14, 2, 6))]
    row = rows["Media/DCIM/IMG_2.HEIC"]
    assert (row["size_manifest"], row["size_on_disk"], row["size_decrypted"]) == ("21000", "22016", "22000")
    assert (row["modified_manifest"], row["padding"]) == ("2023-11-14T22:13:20Z", "valid") and row["modified_on_disk"]

    assert world.run("verify", "--depth", "index", "--local", str(d), BACKUP_PASSWORD=ENC).rc != 0, "a file is missing"
    r = world.run("verify", "--depth", "image", "--local", str(d))
    assert r.rc == 0 and "verification passed (--depth image)" in r
    assert "can't be combined" in world.run("verify", "--local", str(d), "Alex")
    assert "verify --local FOLDER" in world.run("check", str(d))
    assert "not a backup folder" in world.run("verify", "--local", str(world.work))
    assert world.clean()


def test_verify_unknown_backup(world):
    r = world.run("verify", "NOSUCH")
    assert "no backup on Drive matches" in r and world.clean()


# ------------------------------------------------------------------ checker
@pytest.fixture(scope="module")
def checker_backups(tmp_path_factory):
    base = tmp_path_factory.mktemp("ck").resolve()
    return {"plain": make_backup(base / "plain"), "enc": make_backup(base / "enc", "--encrypt", ENC)}


def _rm(rel):
    return lambda d: (d / rel).unlink()


def _status_unfinished(d):
    with open(d / "Status.plist", "rb") as f:
        st = plistlib.load(f)
    st["SnapshotState"] = "new"
    with open(d / "Status.plist", "wb") as f:
        plistlib.dump(st, f, fmt=plistlib.FMT_BINARY)


def _in(d, domain_path):
    fid = file_id(domain_path)
    return d / fid[:2] / fid


CHECKER_CASES = {  # id: (base, password, change, extra args, expected text)
    "plain backup passes": ("plain", "", None, [], "RESULT: OK"),
    "encrypted backup passes": ("enc", ENC, None, [], "decrypted correctly"),
    "wrong password": ("enc", "wrong", None, [], "wrong backup password"),
    "another iPhone's backup": ("plain", "", None, ["--udid", "OTHER0000-000000000000"], "belongs to"),
    "missing file": ("enc", ENC, lambda d: _in(d, "CameraRollDomain-Media/DCIM/IMG_2.HEIC").unlink(), [],
                     "missing from the backup"),
    "truncated file": ("enc", ENC, lambda d: os.truncate(_in(d, "CameraRollDomain-Media/DCIM/IMG_6.HEIC"), 1024), [],
                       "wrong size"),
    "damaged database in an encrypted file": ("enc", ENC, lambda d: damage(_in(d, "HomeDomain-Library/db8.sqlitedb"),
                                                                           4096, 32), [], "SQLite integrity check"),
    "damaged encrypted Manifest.db": ("enc", ENC, lambda d: damage(d / "Manifest.db", 4096, 1024), [],
                                      "Manifest.db is damaged"),
    "damaged plain Manifest.db": ("plain", "", lambda d: damage(d / "Manifest.db", 4096, 1024), [],
                                  "Manifest.db is damaged"),
    "unfinished backup": ("plain", "", _status_unfinished, ["--depth", "image"], "did not complete"),
    "missing Info.plist": ("plain", "", _rm("Info.plist"), ["--depth", "image"], "not a complete backup"),
}


@pytest.mark.parametrize("case", CHECKER_CASES, ids=list(CHECKER_CASES))
def test_checker(world, checker_backups, case):
    base, password, change, extra, expected = CHECKER_CASES[case]
    d = world.work / "ck"
    shutil.copytree(checker_backups[base], d)
    if change:
        change(d)
    if "--udid" not in extra:
        extra = ["--udid", U, *extra]
    r = world.checker(d, *extra, "--password-stdin", password=password)
    assert expected in r and "Traceback" not in r, r.out
    if expected == "decrypted correctly":
        assert "RESULT: OK" in r


def test_checker_progress(world):
    d = make_backup(world.work / "plain")
    r = world.checker(d, ISTASH_PROGRESS_SECS="0")
    assert re.search(r"read [0-9,]+ of [0-9,]+ files", r.out), r.out


# ------------------------------------------------------------------ names
def test_folder_renames(world):
    world.run("backup")
    (world.drive / label("Test iPhone")).rename(world.drive / f"{U}.sparsebundle")   # an old UDID-only folder
    r = world.run("backup")
    assert world.folders() == [label("Test iPhone")] and "renaming on Drive" in r
    assert "Incremental" in r and world.clean(), "old UDID-only folder renamed, backup continued incrementally"
    world.run("backup", FAKE_NAME="Alex’s iPhone")
    assert world.folders() == [label("Alex’s iPhone")] and world.clean(), "phone renamed: folder renamed"
    assert "Alex’s iPhone (iPhone 15 Pro)" in world.run("list"), "list shows the readable name"


def test_matching_by_name(world):
    world.run("backup", FAKE_NAME="Alex’s iPhone")
    assert world.same_as_phone("alex"), "mount/unmount by part of the name (case-insensitive)"
    r = world.run("backup", "ALEX", FAKE_NAME="Alex’s iPhone")
    assert "Incremental" in r and world.clean(), "backup by part of the name"
    assert "no backup on Drive matches" in world.run("backup", "nosuchphone"), "backup by unknown name: clear error"
    r = world.run("verify", "15 pro")
    assert "verification passed" in r and world.clean(), "verify by part of the name"
    shutil.copytree(world.drive / label("Alex’s iPhone"),
                    world.drive / label("Other iPhone", "OTHER000-0000000000000000"))
    assert "matches several backups" in world.run("verify", "iphone"), "ambiguous name lists the matches"
    assert "no backup on Drive matches" in world.run("verify", "nosuchphone"), "unknown name: clear error"
    shutil.copytree(world.drive / label("Alex’s iPhone"), world.drive / f"Duplicate [{U}].sparsebundle")
    r = world.run("backup")
    assert "backup folders for" in r and world.clean(), "two folders for one iPhone: refused"


# ------------------------------------------------------------------ progress
@pytest.fixture
def plain_finder_backup(world):
    return make_backup(world.work / "finder" / U, "--files", "20", "--name", "Finder iPhone")


def import_logs(world):
    return "".join(p.read_text(errors="replace") for p in world.logs.glob("*-import-*.log"))


def test_import_progress(world, plain_finder_backup):
    r = world.run("import", str(plain_finder_backup), ISTASH_PROGRESS_SECS="1", FAKE_DITTO_SLEEP="3")
    assert "[3/5] copying" in r and "[5/5] uploading" in r and world.clean(), "numbered steps"
    assert re.search(r"copying: .* of .* \([0-9]+%\)", r.out), "progress while copying"
    assert "0 differences found" in r, "verification result reported"
    assert "[4/5] verifying" in import_logs(world), "import writes a log file"
    assert f"  iphonestash {__version__} (Python " in import_logs(world), "version in the import log"


def test_import_copy_differs(world, plain_finder_backup):
    r = world.run("import", str(plain_finder_backup), FAKE_DITTO_CORRUPT="1")
    assert "copy differs" in r and "Manifest.db" in r
    assert world.folders() == [] and world.clean(), "nothing uploaded"


def test_import_ctrl_c(world, plain_finder_backup):
    r = world.interrupt("import", str(plain_finder_backup), after=4, ISTASH_PROGRESS_SECS="1", FAKE_DITTO_SLEEP="6")
    time.sleep(1)
    assert r.rc == 130, r.out
    left = subprocess.run(["pgrep", "-lf", f"{world.work}/"], capture_output=True, text=True).stdout
    assert not left, f"processes left behind: {left}"
    assert world.folders() == [] and world.clean(), "nothing left, Drive untouched"
    assert "unfinished local copy deleted" in import_logs(world), "clean-up messages still reach the import log"


def test_backup_steps(world):
    r = world.run("backup", ISTASH_PROGRESS_SECS="1")
    for i in range(1, 6):
        assert f"[{i}/5]" in r
    assert world.clean()
