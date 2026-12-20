"""Unit tests for the idb package. Run: uv run pytest -m 'not integration'"""
import os
import tempfile
import unittest
from unittest import mock

import json

from idb import config, job, log, names, paths, remote, stream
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


class Sizes(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(config.parse_size("32G"), 32 * 1024 ** 3)
        self.assertEqual(config.parse_size("500mb"), 500 * 1024 ** 2)
        self.assertEqual(config.parse_size("1.5T"), int(1.5 * 1024 ** 4))
        self.assertEqual(config.parse_size("4096"), 4096)
        self.assertIsNone(config.parse_size("lots"))

    def test_stream_settings(self):
        with tempfile.TemporaryDirectory() as d:
            s = config.load({"IDB_CONFIG": f"{d}/none", "HOME": d})
            self.assertEqual((s.mode, s.stream_limit, s.stream_reserve), ("stream", 32 * 1024 ** 3, 2 * 1024 ** 3))
            with mock.patch.object(log, "log"), self.assertRaises(Fatal):
                config.load({"IDB_CONFIG": f"{d}/none", "IDB_STREAM_LIMIT": "big"})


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


class RemoveTree(unittest.TestCase):
    def test_refuses_with_a_mount_inside(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            os.makedirs(f"{d}/stage/stream.sparsebundle/bands")
            mounts = f"/dev/disk3s5 on / (apfs)\nlocalhost:/x on {d}/stage/stream.sparsebundle (nfs, nodev)\n"
            with mock.patch("idb.paths.subprocess.run", return_value=mock.Mock(stdout=mounts)), \
                 mock.patch("idb.log.log"):
                self.assertFalse(paths.remove_tree(f"{d}/stage"))
            self.assertTrue(os.path.isdir(f"{d}/stage/stream.sparsebundle/bands"), "nothing deleted")
            with mock.patch("idb.paths.subprocess.run", return_value=mock.Mock(stdout="/dev/disk3s5 on / (apfs)\n")):
                self.assertTrue(paths.remove_tree(f"{d}/stage"))
            self.assertFalse(os.path.exists(f"{d}/stage"))
