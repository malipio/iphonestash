"""Test harness for the integration tests (test_integration.py).

Nothing here touches a real iPhone, Google Drive, the Keychain or your config:
  * fake-bin/ replaces idevice_id, ideviceinfo and idevicebackup2 (synthetic backups from
    make_backup.py) and wraps rclone and ditto to simulate failures
  * an rclone "local" remote in each test's temporary folder stands in for Google Drive
  * disk images, encryption, compaction, fsck, mounting and syncing run for real

Each test gets a fresh folder under pytest's basetemp; pytest keeps the last three runs, so the
logs of a failed test can be inspected there (the path is printed with the failure).
"""
from __future__ import annotations

import filecmp
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "iphonestash"
FAKE_BIN = ROOT / "tests" / "fake-bin"
MAKE_BACKUP = ROOT / "tests" / "make_backup.py"
U = "FAKE0000-0000000000AABBCC"


def real_rclone() -> str | None:
    path = os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if Path(p) != FAKE_BIN)
    return shutil.which("rclone", path=path)


def label(name: str, udid: str = U) -> str:
    return f"{name} (iPhone 15 Pro) [{udid}].sparsebundle"


def file_id(domain_path: str) -> str:
    return hashlib.sha1(domain_path.encode()).hexdigest()


def same_tree(a: Path, b: Path) -> bool:
    """Like `diff -rq a b`: the same files with the same contents."""
    def files(root: Path) -> list[str]:
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    fa, fb = files(a), files(b)
    return fa == fb and all(filecmp.cmp(a / f, b / f, shallow=False) for f in fa)


def make_backup(dest: Path, *args: str, udid: str = U) -> Path:
    subprocess.run([sys.executable, "-I", str(MAKE_BACKUP), str(dest), udid, *args], check=True)
    return dest


@dataclass
class Result:
    rc: int
    out: str

    def __contains__(self, text: str) -> bool:
        return text in self.out


class World:
    """One isolated test setup: fake phone, local "Drive", staging, logs."""

    def __init__(self, work: Path):
        self.work = work
        self.drive = work / "drive" / "iPhoneBackups"
        self.stage = work / "stage"
        self.ref = work / "ref"
        self.logs = work / "logs"
        self.drive.mkdir(parents=True)
        self.stage.mkdir()
        (work / "rclone.conf").write_text("[testdrive]\ntype = local\n")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("ISTASH_", "FAKE_", "RCLONE_")) and k != "BACKUP_PASSWORD"}
        env.update(
            PATH=f"{FAKE_BIN}{os.pathsep}{os.environ.get('PATH', '')}", REF=str(self.ref),
            REAL_RCLONE=real_rclone() or "rclone", RCLONE_CONFIG=str(work / "rclone.conf"),
            ISTASH_CONFIG=str(work / "ips.conf"), ISTASH_REMOTE="testdrive", ISTASH_REMOTE_DIR=str(self.drive),
            ISTASH_STAGING=str(self.stage), ISTASH_LOG_DIR=str(self.logs), ISTASH_PASSPHRASE="test-pass",
            ISTASH_IMAGE_SIZE="2g", ISTASH_BAND_MB="8",
        )
        self.env = env
        self._n = 0

    def _logfile(self, args) -> Path:
        self._n += 1
        return self.work / f"{self._n:02d}-{'-'.join(args)[:40].replace('/', '_')}.log"

    def run(self, *args: str, **env: str) -> Result:
        """Run the tool; stdin is closed, stdout and stderr are combined (and saved to a log)."""
        p = subprocess.run([str(TOOL), *args], env={**self.env, **env}, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        self._logfile(args).write_text(p.stdout)
        return Result(p.returncode, p.stdout)

    def interrupt(self, *args: str, after: float = 0, at: str = "", sig: int = signal.SIGINT, **env: str) -> Result:
        """Start the tool in its own process group and press Ctrl-C (SIGINT, or `sig`) once it has printed `at`
        and `after` more seconds have passed."""
        log = self._logfile(args)
        with open(log, "w") as f:
            p = subprocess.Popen([str(TOOL), *args], env={**self.env, **env}, stdin=subprocess.DEVNULL,
                                 stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + 60
            while at not in log.read_text(errors="replace") and p.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            time.sleep(after)
            os.killpg(p.pid, sig)
            rc = p.wait(timeout=120)
        time.sleep(1)
        return Result(rc, log.read_text(errors="replace"))

    def checker(self, folder: Path, *args: str, password: str = "", **env: str) -> Result:
        p = subprocess.run([sys.executable, "-m", "ips.checker", str(folder), *args], cwd=ROOT,
                           env={**self.env, **env}, input=password, capture_output=True, text=True)
        return Result(p.returncode, p.stdout + p.stderr)

    # --- state of the fake Drive and of this Mac
    def folders(self) -> list[str]:
        return sorted(p.name for p in self.drive.glob("*.sparsebundle"))

    def snap(self) -> str:
        """Fingerprint of everything on the fake Drive."""
        h = hashlib.md5()
        for p in sorted(self.drive.rglob("*")):
            if p.is_file():
                h.update(str(p.relative_to(self.drive)).encode() + p.read_bytes())
        return h.hexdigest()

    def clean(self) -> bool:
        """Nothing left locally: staging empty (Finder's .DS_Store aside), nothing mounted or attached."""
        leftovers = [p for p in self.stage.iterdir() if p.name != ".DS_Store"]
        mounts = subprocess.run(["mount"], capture_output=True, text=True).stdout
        images = subprocess.run(["hdiutil", "info"], capture_output=True, text=True).stdout
        return not leftovers and str(self.work) not in mounts and str(self.work) not in images

    def band_times(self, name: str = "Test iPhone") -> dict:
        """Modification time of every band of a backup on the fake Drive."""
        return {p.name: p.stat().st_mtime_ns for p in (self.drive / label(name) / "bands").iterdir()}

    def leftover_processes(self) -> str:
        """Processes (rclone, fake tools) still running with this test's folder in their command line."""
        return subprocess.run(["pgrep", "-lf", f"{self.work}/"], capture_output=True, text=True).stdout

    def same_as_phone(self, match: str = U) -> bool:
        """Mount by name, compare with what the fake phone produced, unmount."""
        try:
            return (self.run("mount", match).rc == 0
                    and same_tree(self.ref / U, self.stage / U / "mnt" / U))
        finally:
            self.run("unmount", match)

    def detach_all(self) -> None:
        info = subprocess.run(["hdiutil", "info"], capture_output=True, text=True).stdout
        for line in info.splitlines():
            if line.startswith("/dev/") and str(self.work) in line:
                subprocess.run(["hdiutil", "detach", "-force", line.split()[0]], capture_output=True)


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path.resolve())       # resolved: mount and hdiutil report /private/var/…
    yield w
    w.detach_all()
