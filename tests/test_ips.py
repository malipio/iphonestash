"""Unit tests for the ips package. Run: uv run pytest -m 'not integration'"""
import os
import resource
import tempfile
import unittest
from unittest import mock

import contextlib
import io
import json
import sqlite3
import subprocess

from ips import checker, config, crypto, evidence, job, log, names, paths, remote, stats, stream
from ips.log import Fatal

U = "FAKE0000-0000000000AABBCC"


class Names(unittest.TestCase):
    def test_label(self):
        self.assertEqual(names.remote_label("iPhone Alex", "iPhone16,1", U),
                         f"iPhone Alex (iPhone 15 Pro) [{U}].sparsebundle")

    def test_label_unsafe_chars_unknown_model(self):
        self.assertEqual(names.remote_label("a/b: [weird]   name", "iPhone99,9", U),
                         f"ab weird name (iPhone99,9) [{U}].sparsebundle")

    def test_label_empty_name(self):
        self.assertEqual(names.remote_label("", "iPhone17,1", U), f"iPhone (iPhone 16 Pro) [{U}].sparsebundle")

    def test_label_truncated(self):
        self.assertEqual(len(names.clean_label("x" * 100)), 60)

    def test_udid_of_folder(self):
        self.assertEqual(names.udid_of_folder(f"iPhone Alex (iPhone 15 Pro) [{U}].sparsebundle"), U)
        self.assertEqual(names.udid_of_folder(f"{U}.sparsebundle"), U)
        self.assertEqual(names.udid_of_folder("Some other folder"), "")

    def test_display_name(self):
        self.assertEqual(names.display_name(f"iPhone Alex (iPhone 15 Pro) [{U}].sparsebundle"),
                         "iPhone Alex (iPhone 15 Pro)")


class Config(unittest.TestCase):
    TEXT = """# comment
ISTASH_REMOTE = mydrive   # trailing comment
ISTASH_REMOTE_DIR="My Backups # not a comment"
  ISTASH_STAGING='/Volumes/Ext/stage'
ISTASH_PASSPHRASE=never
ISTASH_BAND_MB=128
not a setting
ISTASH_KEEP_LOCAL=a#b
"""

    def test_parse(self):
        v = config.parse_config(self.TEXT)
        self.assertEqual(v["ISTASH_REMOTE"], "mydrive")
        self.assertEqual(v["ISTASH_REMOTE_DIR"], "My Backups # not a comment")
        self.assertEqual(v["ISTASH_STAGING"], "/Volumes/Ext/stage")
        self.assertEqual(v["ISTASH_KEEP_LOCAL"], "a#b")
        self.assertNotIn("ISTASH_PASSPHRASE", v)

    def test_env_wins_and_empty_means_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config")
            with open(p, "w") as f:
                f.write(self.TEXT)
            env = {"ISTASH_CONFIG": p, "ISTASH_REMOTE": "envdrive", "ISTASH_STAGING": ""}
            s = config.load(env)
            self.assertEqual(s.remote, "envdrive")
            self.assertTrue(s.staging.endswith("Library/Caches/iphone-gdrive-backup"))   # env "" wins, then default
            self.assertEqual(s.band_mb, 128)
            self.assertEqual(s.passphrase_env, "")

    def test_legacy_state_names_unchanged(self):
        # Existing Keychain items, config files, staging (locks, pending uploads) and logs use the old name.
        s = config.load({"ISTASH_CONFIG": "/nonexistent/config"})
        home = os.path.expanduser("~")
        self.assertEqual((config.KC_SERVICE, config.KC_ACCOUNT), ("iphone-gdrive-backup", "image-passphrase"))
        self.assertEqual(config.config_path({}), f"{home}/.config/iphone-gdrive-backup/config")
        self.assertEqual(s.staging, f"{home}/Library/Caches/iphone-gdrive-backup")
        self.assertEqual(s.log_dir, f"{home}/Library/Logs/iphone-gdrive-backup")

    def test_save_replaces_line(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"ISTASH_CONFIG": os.path.join(d, "sub", "config")}
            config.save_config("ISTASH_REMOTE", "a", env)
            config.save_config("ISTASH_BAND_MB", "8", env)
            config.save_config("ISTASH_REMOTE", "b", env)
            with open(env["ISTASH_CONFIG"]) as f:
                self.assertEqual(f.read(), "ISTASH_BAND_MB=8\nISTASH_REMOTE=b\n")


class Rclone(unittest.TestCase):
    def setUp(self):
        self.s = config.load({"ISTASH_REMOTE": "r", "ISTASH_REMOTE_DIR": "d"})

    def test_listing_ok(self):
        with mock.patch.object(remote, "_rclone", return_value=(0, f"a [{U}].sparsebundle/\nother/\nx.incomplete\n")):
            self.assertEqual(remote.remote_listing(self.s), [f"a [{U}].sparsebundle"])

    def test_listing_missing_folder(self):
        with mock.patch.object(remote, "_rclone", return_value=(3, "directory not found")):
            self.assertEqual(remote.remote_listing(self.s), [])

    def test_listing_unreachable_is_fatal(self):
        with mock.patch.object(remote, "_rclone", return_value=(1, "network down")), \
             mock.patch.object(log, "log"):
            with self.assertRaises(Fatal):
                remote.remote_listing(self.s)

    def test_has(self):
        for rc, o, want in ((0, "x\n", True), (0, "", False), (3, "", False)):
            with mock.patch.object(remote, "_rclone", return_value=(rc, o)):
                self.assertEqual(remote.remote_has("r:d/x"), want)
        with mock.patch.object(remote, "_rclone", return_value=(7, "auth")), mock.patch.object(log, "log"):
            with self.assertRaises(Fatal):
                remote.remote_has("r:d/x")

    def test_duplicate_folders_refused(self):
        with mock.patch.object(remote, "_rclone",
                               return_value=(0, f"a [{U}].sparsebundle/\nb [{U}].sparsebundle/\n")), \
             mock.patch.object(log, "log"):
            with self.assertRaises(Fatal):
                remote.find_remote(self.s, U)


class Lock(unittest.TestCase):
    def test_lock_busy_stale_and_takeover(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(log, "log"):
            lk = job.take_lock(d, U)
            with open(f"{lk}/pid") as f:
                self.assertEqual(int(f.read()), os.getpid())
            with self.assertRaises(Fatal):              # held by us (a live process)
                job.take_lock(d, U)
            with open(f"{lk}/pid", "w") as f:
                f.write("999999\n")                     # stale
            job.take_lock(d, U)


class Cleanup(unittest.TestCase):
    def test_failure_discards_unless_upload_pending(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("ips.job.log"):
            s = config.load({"ISTASH_STAGING": d})
            for pending, survives in ((False, False), (True, True)):
                stage = os.path.join(d, U)
                os.makedirs(stage, exist_ok=True)
                if pending:
                    open(os.path.join(stage, "pending-upload"), "w").close()
                with self.assertRaises(Fatal):
                    with job.Job(s) as j:
                        j.take_lock(U)
                        j.discard = stage
                        raise Fatal("x")
                self.assertEqual(os.path.isdir(stage), survives)
                self.assertFalse(os.path.exists(f"{d}/{U}.lock"))

    def test_success_keeps_stage(self):
        with tempfile.TemporaryDirectory() as d:
            s = config.load({"ISTASH_STAGING": d})
            stage = os.path.join(d, U)
            os.makedirs(stage)
            with job.Job(s) as j:
                j.discard = stage
            self.assertTrue(os.path.isdir(stage))


class Format(unittest.TestCase):
    def test_human_duration(self):
        self.assertEqual(log.human(0), "0.0 B")
        self.assertEqual(log.human(1536), "1.5 KB")
        self.assertEqual(log.duration(45), "45s")
        self.assertEqual(log.duration(185), "3m 05s")
        self.assertEqual(log.duration(3720), "1h 02m")


if __name__ == "__main__":
    unittest.main()


class Sizes(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(config.parse_size("32G"), 32 * 1024 ** 3)
        self.assertEqual(config.parse_size("500mb"), 500 * 1024 ** 2)
        self.assertEqual(config.parse_size("1.5T"), int(1.5 * 1024 ** 4))
        self.assertEqual(config.parse_size("4096"), 4096)
        self.assertIsNone(config.parse_size("lots"))

    def test_stream_settings(self):
        with tempfile.TemporaryDirectory() as d:
            s = config.load({"ISTASH_CONFIG": f"{d}/none", "HOME": d})
            self.assertEqual((s.mode, s.stream_limit, s.stream_reserve), ("stream", 32 * 1024 ** 3, 2 * 1024 ** 3))
            with mock.patch.object(log, "log"), self.assertRaises(Fatal):
                config.load({"ISTASH_CONFIG": f"{d}/none", "ISTASH_STREAM_LIMIT": "big"})


class StreamCache(unittest.TestCase):
    def meta(self, root, rel, size, dirty, ranges):
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        with open(os.path.join(root, rel), "w") as f:
            json.dump({"Size": size, "Dirty": dirty, "Rs": [{"Pos": p, "Size": n} for p, n in ranges]}, f)

    def test_dirty_files(self):
        with tempfile.TemporaryDirectory() as d:
            self.meta(d, "bands/0", 64, True, [(0, 64)])
            self.meta(d, "bands/1", 64, False, [(0, 8)])            # only read
            self.meta(d, "bands/2", 64, True, [(0, 8), (32, 32)])   # dirty but not fully cached
            self.meta(d, "bands/._0", 4096, True, [(0, 4096)])      # AppleDouble litter
            self.meta(d, "._.", 4096, True, [(0, 4096)])
            self.meta(d, ".DS_Store", 10, True, [(0, 10)])
            self.meta(d, "token", 0, True, [])
            self.assertEqual(stream.dirty_files(d),
                             [("bands/0", 64, True), ("bands/2", 64, False), ("token", 0, True)])

    def test_find_root(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(f"{d}/gdrive/iPhoneBackups/A [x].sparsebundle/bands")
            self.assertEqual(stream.find_root(d, "A [x].sparsebundle"), f"{d}/gdrive/iPhoneBackups/A [x].sparsebundle")
            with mock.patch.object(log, "log"), self.assertRaises(Fatal):
                stream.find_root(d, "B.sparsebundle")


class Stats(unittest.TestCase):
    H = "ab" + "0" * 38

    def test_compare(self):
        old = {"same": (1, 10, 5), f"ab/{self.H}": (7, 11, 5), "gone": (3, 12, 5), "in-place": (4, 13, 5)}
        new = {"same": (1, 10, 5), f"ab/{self.H}": (7, 99, 5), "added": (0, 14, 6), "in-place": (4, 13, 6)}
        self.assertEqual(stats.compare(old, new), [
            {"id": self.H, "old": 7, "new": 7}, {"id": "added", "old": None, "new": 0},
            {"id": "gone", "old": 3, "new": None}, {"id": "in-place", "old": 4, "new": 4}])

    def test_file_id(self):
        self.assertEqual(stats.file_id(f"ab/{self.H}"), self.H)
        self.assertEqual(stats.file_id("Manifest.db"), "Manifest.db")
        self.assertEqual(stats.file_id(f"Snapshot/ab/{self.H}"), f"Snapshot/ab/{self.H}")

    def test_band_numbers(self):
        self.assertEqual(stats.band_numbers(["bands/7a7", "bands/3", "token", "Info.plist", "bands/._3"]), [3, 1959])

    def test_list_files(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(stats.list_files(f"{d}/none"), {})
            os.makedirs(f"{d}/ab")
            for name in ("ab/x", "y"):
                with open(f"{d}/{name}", "w") as f:
                    f.write(name)
            self.assertEqual({p: v[0] for p, v in stats.list_files(d).items()}, {"ab/x": 4, "y": 1})

    def test_partial_line_removed(self):
        with tempfile.TemporaryDirectory() as d:
            path = f"{d}/stats.jsonl"
            stats._append_line(path, '{"run": 1}')
            old = resource.getrlimit(resource.RLIMIT_FSIZE)
            resource.setrlimit(resource.RLIMIT_FSIZE, (100, old[1]))    # like a disk that fills up mid-line
            try:
                with self.assertRaises(OSError):
                    stats._append_line(path, "x" * 1000)
            finally:
                resource.setrlimit(resource.RLIMIT_FSIZE, old)
            stats._append_line(path, '{"run": 3}')
            with open(path, encoding="utf-8") as f:
                self.assertEqual([json.loads(x)["run"] for x in f], [1, 3])

    def test_errors_never_escape_and_never_name_a_file(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(stats, "log") as logged:
            rs = stats.RunStats(mock.Mock(log_dir=f"{d}/logs"), U, "stream")
            job_ = mock.Mock(stream=None)
            job_.progress.side_effect = PermissionError(13, "Permission denied", f"{d}/ab/{self.H}")
            rs.attached(job_, d, d)
            job_.progress.side_effect = None
            job_.progress.return_value = {"y": (1, 2, 3)}
            rs.backed_up(job_, d)
            rs.save_streamed([], f"{d}/none")
            text = "\n".join(c.args[0] for c in logged.call_args_list)
            self.assertIn("could not list the files of the backup (PermissionError: Permission denied)", text)
            self.assertNotIn(self.H, text)
            self.assertFalse(os.path.exists(f"{d}/.iphonestash"), "unknown changes: no history")
            with open(f"{d}/logs/stats.jsonl") as f:
                self.assertIsNone(json.loads(f.read())["files_received"])


class RemoveTree(unittest.TestCase):
    def test_refuses_with_a_mount_inside(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            os.makedirs(f"{d}/stage/stream.sparsebundle/bands")
            mounts = f"/dev/disk3s5 on / (apfs)\nlocalhost:/x on {d}/stage/stream.sparsebundle (nfs, nodev)\n"
            with mock.patch("ips.paths.subprocess.run", return_value=mock.Mock(stdout=mounts)), \
                 mock.patch("ips.log.log"):
                self.assertFalse(paths.remove_tree(f"{d}/stage"))
            self.assertTrue(os.path.isdir(f"{d}/stage/stream.sparsebundle/bands"), "nothing deleted")
            with mock.patch("ips.paths.subprocess.run", return_value=mock.Mock(stdout="/dev/disk3s5 on / (apfs)\n")):
                self.assertTrue(paths.remove_tree(f"{d}/stage"))
            self.assertFalse(os.path.exists(f"{d}/stage"))


class Power(unittest.TestCase):
    """`hdiutil compact` refuses on battery, so compaction is skipped then."""

    def _ps(self, stdout, rc=0):
        from ips import image
        res = mock.Mock(returncode=rc, stdout=stdout)
        with mock.patch("ips.image.subprocess.run", return_value=res):
            return image.on_battery()

    def test_battery(self):
        self.assertTrue(self._ps("Now drawing from 'Battery Power'\n -InternalBattery-0 67%; discharging\n"))

    def test_ac_power(self):
        self.assertFalse(self._ps("Now drawing from 'AC Power'\n -InternalBattery-0 80%; charging\n"))

    def test_desktop_or_pmset_failure(self):
        self.assertFalse(self._ps("Now drawing from 'AC Power'\n"))
        self.assertFalse(self._ps("", rc=1))


class Version(unittest.TestCase):
    def test_version_switch_and_help(self):
        import contextlib
        import io

        import ips
        from ips import cli
        for arg in ("--version", "version"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main([arg], prog="iphonestash"), 0)
            self.assertEqual(out.getvalue(), f"iphonestash {ips.__version__}\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {"ISTASH_CONFIG": "/nonexistent"}):
            self.assertEqual(cli.main(["help"], prog="iphonestash"), 0)
        self.assertTrue(out.getvalue().startswith(f"iphonestash {ips.__version__} — "))

    def test_about(self):
        import ips
        self.assertRegex(ips.about(), rf"^iphonestash {ips.__version__} \(Python [0-9.]+, macOS [0-9.?]+\)$")


class Crypto(unittest.TestCase):
    def test_unwrap_rfc3394(self):
        data = "00112233445566778899aabbccddeeff"
        for bits, plain, wrapped in (       # RFC 3394, sections 4.1, 4.3, 4.5 and 4.6
                (128, data, "1fa68b0a8112b447aef34bd8fb5a7b829d3e862371d2cfe5"),
                (256, data, "64e8c3f9ce0f5ba263e9777905818a2a93c8191e7d6e8ae7"),
                (256, data + "0001020304050607", "a8f9bc1612c68b3ff6e6f4fbe30e71e4769c8b80a32cb8958cd5d17d6b254da1"),
                (256, data + "000102030405060708090a0b0c0d0e0f",
                 "28c9f404c4b810f4cbccb35cfb87f8263f5786e2d80ed326cbc7f0e71a99f43bfb988b9b7a02dd21")):
            kek, w = bytes(range(bits // 8)), bytes.fromhex(wrapped)
            self.assertEqual(crypto.unwrap_key(kek, w), bytes.fromhex(plain))
            self.assertIsNone(crypto.unwrap_key(kek[::-1], w), "wrong key")
            self.assertIsNone(crypto.unwrap_key(kek, w[:-1]), "not whole blocks")
        self.assertIsNone(crypto.unwrap_key(kek, b""))

    def decrypt(self, data, key, **kw):
        with tempfile.TemporaryDirectory() as d:
            with open(f"{d}/src", "wb") as f:
                f.write(data)
            res = crypto.decrypt_file(key, f"{d}/src", f"{d}/dst", **kw)
            with open(f"{d}/dst", "rb") as f:
                return res, f.read()

    def test_aes_vector(self):
        res, plain = self.decrypt(bytes.fromhex("8ea2b7ca516745bfeafc49904b496089"), bytes(range(32)))  # FIPS 197, C.3
        self.assertEqual(plain.hex(), "00112233445566778899aabbccddeeff")
        self.assertEqual(res, (None, 16, plain), "no valid padding")

    def test_files_encrypted_by_openssl(self):
        key = os.urandom(32)
        for size in (0, 1, 15, 16, 17, crypto.CHUNK - 1, crypto.CHUNK, 3 * crypto.CHUNK + 5):
            data = os.urandom(size)
            enc = subprocess.run(["/usr/bin/openssl", "enc", "-e", "-aes-256-cbc", "-K", key.hex(), "-iv", "00" * 16],
                                 input=data, capture_output=True, check=True).stdout
            read = []
            res, plain = self.decrypt(enc, key, tick=read.append)
            self.assertEqual((res.length, res.raw, sum(read)), (size, len(enc), len(enc)))
            self.assertEqual(plain[:size], data)

    def test_not_decryptable(self):
        self.assertEqual(self.decrypt(b"", bytes(32))[0], (None, 0, b""))
        for data, key in ((b"x" * 33, bytes(32)), (b"x" * 32, b"short")):
            with self.assertRaises(crypto.CryptoError):
                self.decrypt(data, key)

    def test_full_disk_is_not_a_damaged_file(self):
        with tempfile.TemporaryDirectory() as d:
            with open(f"{d}/src", "wb") as f:
                f.write(bytes(32))
            full = mock.Mock(write=mock.Mock(side_effect=OSError(28, "No space left on device")))
            with self.assertRaisesRegex(crypto.TempFileError, "out of disk space"):
                crypto._write(full, memoryview(b"x"))
            with self.assertRaises(crypto.TempFileError):
                crypto.decrypt_file(bytes(32), f"{d}/src", f"{d}/no/such/folder")
            with self.assertRaises(FileNotFoundError):
                crypto.decrypt_file(bytes(32), f"{d}/none", f"{d}/dst")


class Md5(unittest.TestCase):
    H1, H2 = "1" * 32, "2" * 32

    def test_parse(self):
        self.assertEqual(stream.parse_md5(f"{self.H1}  bands/3\n"), ("bands/3", self.H1))
        self.assertEqual(stream.parse_md5(f"{' ' * 32}  a  b\n"), ("a  b", ""), "no MD5 stored")

    def test_compare(self):
        stored = {"bands/0": self.H1, "bands/1": self.H1, "bands/2": self.H1, "bands/3": "", "token": self.H2}
        read = {"bands/0": self.H1, "bands/1": self.H2, "bands/3": self.H1, "token": self.H2}
        self.assertEqual([p for p, _ in stream.compare_md5(stored, read)], ["bands/1", "bands/2", "bands/3"])
        self.assertEqual(stream.compare_md5({**stored, "bands/3": self.H1}, {**stored, "bands/3": self.H1}), [])


    def check(self, *results):
        """md5_check() when `rclone md5sum` gives these results: (problems, calls of _md5sum)."""
        s = config.load({"ISTASH_CONFIG": "/nonexistent"})
        with mock.patch.object(stream, "_md5sum", side_effect=results) as md5sum, mock.patch.object(stream, "log"), \
             mock.patch.object(remote, "remote_has", return_value=True):
            return stream.md5_check(s, job.Job(s), "x", {}, "log"), md5sum.call_args_list

    def test_bands_that_could_not_be_read_are_read_again(self):
        stored = {"bands/0": self.H1, "bands/1": self.H2}
        bad, calls = self.check((0, stored), (1, {"bands/0": self.H1}), (0, {"bands/1": self.H2}))
        self.assertEqual((bad, calls[2][1]["only"]), ([], ["bands/1"]))
        bad, _ = self.check((0, stored), (1, {"bands/0": self.H1}), (1, {}))
        self.assertEqual([p for p, _ in bad], ["bands/1"])
        bad, calls = self.check((0, stored), (0, {**stored, "bands/0": self.H2}))
        self.assertEqual(([p for p, _ in bad], len(calls)), (["bands/0"], 2), "a different MD5 is final")


class StreamCheck(unittest.TestCase):
    """An error while reading is only about the backup if the disk isn't full and Drive can be reached."""

    def setUp(self):
        self.st = stream.Stream(config.load({"ISTASH_CONFIG": "/nonexistent"}), U, "x", "log", readonly=True)
        self.st.proc = mock.Mock(poll=mock.Mock(return_value=None))
        for p in (mock.patch.object(log, "log"), mock.patch.object(stream, "log")):
            p.start()
            self.addCleanup(p.stop)

    def test_drive_asked_only_after_errors_and_not_every_time(self):
        with mock.patch.object(remote, "remote_has", return_value=True) as has:
            self.st.check()
            self.assertEqual(has.call_count, 0)
            self.st.check(error=True)
            self.st.check(error=True)
            self.assertEqual(has.call_count, 1)
            self.st.check(error=True, now=True)
            self.assertEqual(has.call_count, 2)

    def test_fatal(self):
        with mock.patch.object(remote, "_rclone", return_value=(1, "network down")), self.assertRaises(Fatal):
            self.st.check(error=True)
        self.st.proc.poll.return_value = 0
        with self.assertRaisesRegex(Fatal, "connection to Drive was lost"):
            self.st.check()

    def test_changed_on_drive(self):
        self.st.before = [("bands/0", 5, "monday")]
        with mock.patch.object(remote, "remote_has", return_value=True), \
             mock.patch.object(stream, "listing", return_value=[("bands/0", 5, "tuesday")]), \
             self.assertRaisesRegex(Fatal, "changed during this check"):
            self.st.check(error=True, now=True)

    def test_disk_full(self):
        self.st.guard = stream.DiskGuard(self.st.s, "/", readonly=True)
        with mock.patch("ips.device.free_bytes", return_value=5), \
             self.assertRaisesRegex(Fatal, "out of disk space.*not verified"):
            self.st.check(error=True)


class EvidenceTest(unittest.TestCase):
    def test_only_kinds_on_screen(self):
        self.assertEqual(evidence.domain_kind("AppDomain-com.example.secret"), "AppDomain")
        for path, ext in (("a/b.HEIC", ".heic"), ("a/b", "(none)"), ("a/b.48123456789", "(other)"), (None, "(none)"),
                          ("chat with.John Smith", "(other)"), (".hidden", "(none)")):
            self.assertEqual(evidence.extension(path), ext, path)

    def test_compared(self):
        for args, want in (((100, 112, 100, "valid"), "same size"), ((100, 112, 101, "valid"), "larger"),
                           ((100, 112, 112, "invalid"), "same size"), ((100, 96, None, "unknown"), "smaller"),
                           ((100, 128, None, "unknown"), "larger"), ((100, 101, None, "not encrypted"), "larger"),
                           ((100, None, None, "unknown"), "?")):
            self.assertEqual(evidence.compared(*args), want, args)

    def test_details_file(self):
        ev = evidence.Evidence()
        ev.add("missing", "f1", "HomeDomain", "a\tb\nc \ud800", {"size": 3, "key": b"k", "modified": 0})
        ev.note("f2", padding="valid")
        with tempfile.TemporaryDirectory() as d:
            with open(f"{d}/x", "w") as f:
                f.write("old")
            os.chmod(f"{d}/x", 0o644)
            ev.write_details(f"{d}/x")
            self.assertEqual(os.stat(f"{d}/x").st_mode & 0o777, 0o600)
            with open(f"{d}/x", encoding="utf-8") as f:
                head, row = [x.split("\t") for x in f.read().splitlines()]
        row = dict(zip(head, row))
        self.assertEqual((row["path"], row["size_manifest"]), ("a\\tb\\nc \\ud800", "3"))
        self.assertEqual((row["modified_manifest"], row["modified_on_disk"]), ("1970-01-01T00:00:00Z", ""))


class CheckStopped(unittest.TestCase):
    def test_what_was_found_is_kept(self):
        from conftest import make_backup
        with tempfile.TemporaryDirectory() as d:
            make_backup(f"{d}/100% #1?", "--stale", "1")        # also: characters that mean something in a URI
            calls = []

            def alive(error=False):
                calls.append(error)
                if len(calls) > 60:
                    raise Fatal("disk full")
            with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(Fatal):
                checker.run_check(f"{d}/100% #1?", details=f"{d}/details", alive=alive)
            self.assertIn("1 files differ from the manifest", out.getvalue())
            self.assertNotIn("RESULT", out.getvalue())
            with open(f"{d}/details") as f:
                self.assertEqual(len(f.readlines()), 2)


class CheckerReads(unittest.TestCase):
    def check(self, folder):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = checker.run_check(folder)
        return rc, out.getvalue()

    def test_read_error_that_goes_away(self):
        from conftest import make_backup
        real, failed = checker.Checker.read_file, []

        def flaky(path, tick):
            if len(failed) < errors:
                failed.append(path)
                raise OSError(5, "Input/output error")
            return real(path, tick)
        with tempfile.TemporaryDirectory() as d:
            make_backup(f"{d}/b")
            with mock.patch.object(checker.Checker, "read_file", staticmethod(flaky)):
                errors = 2
                rc, out = self.check(f"{d}/b")
                self.assertEqual((rc, len(failed)), (0, 2), out)
                errors = 1000
                rc, out = self.check(f"{d}/b")
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"([0-9]+) of \1 files could not be read")

    def test_undecodable_name_is_not_shown(self):
        from conftest import make_backup
        with tempfile.TemporaryDirectory() as d:
            make_backup(f"{d}/b")
            with contextlib.closing(sqlite3.connect(f"{d}/b/Manifest.db")) as con:
                con.execute("UPDATE Files SET relativePath = CAST(x'ff736563726574' AS TEXT) WHERE flags = 1")
                con.commit()
            rc, out = self.check(f"{d}/b")
        self.assertEqual(rc, 1)
        self.assertIn("Manifest.db is damaged: text that is not valid UTF-8", out)
        self.assertNotIn("secret", out)

    def test_report_that_cannot_be_written_is_not_a_damaged_backup(self):
        from conftest import make_backup

        class Full(io.StringIO):
            def write(self, text):
                if "integrity check passed" in text:
                    raise OSError(28, "No space left on device")
                return super().write(text)
        out = Full()
        with tempfile.TemporaryDirectory() as d:
            make_backup(f"{d}/b")
            with self.assertRaisesRegex(checker.ReportError, "cannot write the report .No space left"):
                checker.run_check(f"{d}/b", out=out)
        self.assertNotIn("FAIL", out.getvalue())
