"""Unit tests for the idb package. Run: uv run pytest -m 'not integration'"""
import os
import tempfile
import unittest
from unittest import mock

from idb import config, job, log, names, remote
from idb.log import Fatal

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
IDB_REMOTE = mydrive   # trailing comment
IDB_REMOTE_DIR="My Backups # not a comment"
  IDB_STAGING='/Volumes/Ext/stage'
IDB_PASSPHRASE=never
IDB_BAND_MB=128
not a setting
IDB_KEEP_LOCAL=a#b
"""

    def test_parse(self):
        v = config.parse_config(self.TEXT)
        self.assertEqual(v["IDB_REMOTE"], "mydrive")
        self.assertEqual(v["IDB_REMOTE_DIR"], "My Backups # not a comment")
        self.assertEqual(v["IDB_STAGING"], "/Volumes/Ext/stage")
        self.assertEqual(v["IDB_KEEP_LOCAL"], "a#b")
        self.assertNotIn("IDB_PASSPHRASE", v)

    def test_env_wins_and_empty_means_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config")
            with open(p, "w") as f:
                f.write(self.TEXT)
            env = {"IDB_CONFIG": p, "IDB_REMOTE": "envdrive", "IDB_STAGING": ""}
            s = config.load(env)
            self.assertEqual(s.remote, "envdrive")
            self.assertTrue(s.staging.endswith("Library/Caches/iphone-gdrive-backup"))   # env "" wins, then default
            self.assertEqual(s.band_mb, 128)
            self.assertEqual(s.passphrase_env, "")

    def test_save_replaces_line(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"IDB_CONFIG": os.path.join(d, "sub", "config")}
            config.save_config("IDB_REMOTE", "a", env)
            config.save_config("IDB_BAND_MB", "8", env)
            config.save_config("IDB_REMOTE", "b", env)
            with open(env["IDB_CONFIG"]) as f:
                self.assertEqual(f.read(), "IDB_BAND_MB=8\nIDB_REMOTE=b\n")


class Rclone(unittest.TestCase):
    def setUp(self):
        self.s = config.load({"IDB_REMOTE": "r", "IDB_REMOTE_DIR": "d"})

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
        with tempfile.TemporaryDirectory() as d, mock.patch("idb.job.log"):
            s = config.load({"IDB_STAGING": d})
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
            s = config.load({"IDB_STAGING": d})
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
