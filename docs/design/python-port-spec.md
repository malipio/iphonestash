# Python version of iphone-gdrive-backup

**Status:** done. The `.sh` and `backup_check.py` were deleted on 2026-12-20, and the Python version is the only implementation · **Component:** `iphone-gdrive-backup` + `idb/` · **Depends on:** Python 3 (standard library only; written for 3.9+, tested on 3.14)

## 1. Problem
`iphone-gdrive-backup.sh` (941 lines of bash) had reached the point where bash cost more than it
helped:
- hand-written config parsing;
- subshells with EXIT traps for clean-up;
- a background ticker process;
- `set +e`/`PIPESTATUS` juggling;
- JSON/plist parsing with `sed`, `awk` and inline `python3`.

`backup_check.py` (513 lines) was already Python.

## 2. Decisions
- **Python 3, standard library only.** `python3` was already required, the checker can be used as
  a module, and there is nothing to `pip install`. Go and Rust were considered: a single binary
  would be nice, but the checker (plist, SQLite, AES keybag) would have had to be ported, for a
  tool that mostly runs other programs.
- **Side-by-side cutover** (until 2026-12-20). The `.sh` and `backup_check.py` were left
  untouched while real backups ran from them, and the new tool was a separate entry point. On
  2026-12-20 both were deleted before the real-world check (§7), and `backup_check.py` was
  deleted rather than turned into a wrapper.

## 3. Compatibility contract
The Python version reads and writes the same state as the `.sh` did, so everything the `.sh`
left behind (config file, Keychain item, staging folders, backups on Drive) keeps working. While
both versions existed, this also meant they could be used interchangeably:
- the same commands and arguments (`init devices backup list resume import verify check mount
  unmount help`), the same exit codes (0, 1, 2 for usage, 130 on Ctrl-C), and the same log line
  format;
- the same `IDB_*` settings and priority (environment > config file > default), with the same
  config file parsing (quotes, `# comment`; `IDB_PASSPHRASE`/`IDB_CONFIG` never read from the
  file). Until the `.sh` was removed, a unit test checked that bash and Python agreed on the same file;
- the same Keychain item (`iphone-gdrive-backup` / `image-passphrase`);
- the same staging layout (`$STAGING/<UDID>/{backup.sparsebundle, mnt, remote-name,
  pending-upload}`) and **the same lock** (`$STAGING/<UDID>.lock/pid`), so each version respects
  the other's locks;
- the same remote layout (`<name> (<model>) [<UDID>].sparsebundle`, `<UDID>.incomplete`, old
  `<UDID>.sparsebundle` names recognised), log file names, and image parameters.

## 4. Layout
| Path | Contents |
|---|---|
| `iphone-gdrive-backup` | launcher (`#!/usr/bin/env -S python3 -I`), adds its folder to `sys.path` |
| `idb/cli.py` | commands, usage text, signal handling, per-device loop |
| `idb/workflow.py` | backup, verify and import of one device |
| `idb/remote.py` | rclone: listing, lookup, markers, rename, download, upload |
| `idb/image.py` | passphrase, hdiutil create/attach/detach/compact, fsck |
| `idb/device.py` | idevice_id/ideviceinfo, free-space check |
| `idb/job.py` | lock, `Job` clean-up context, progress `Ticker` |
| `idb/config.py`, `idb/names.py`, `idb/paths.py`, `idb/log.py`, `idb/run.py` | settings, folder names, local paths, logging, subprocess helpers |
| `idb/checker.py` | the backup checker (was `backup_check.py`), with the entry point `run_check()`; also `python3 -m idb.checker` |
| `tests/` | pytest: unit tests (`test_idb.py`), integration tests (`test_integration.py`, harness in `conftest.py`), fake tools in `fake-bin/` |
| `pyproject.toml` | development tooling only (uv: pytest, ruff); nothing to install to run the tool |

## 5. Design changes (same behaviour)
- **Clean-up:** each device runs inside a `Job` context manager (mount, fsck device, unfinished
  stage, lock). Its exit does what the `.sh` EXIT trap did. SIGINT is ignored while cleaning up.
- **Errors:** `die()` logs `ERROR: …` and raises `Fatal`. One device failing doesn't stop the
  others; Ctrl-C (SIGINT or SIGTERM) stops the loop and exits 130.
- **Progress:** a thread replaces the background ticker; the import copy is measured with
  `os.statvfs`.
- **Checker in-process:** output is tee'd to the log and the terminal, as before.
- **Import log:** fd 2 is redirected to a `tee` running in its own session, so child-process
  output is logged too and clean-up messages still reach the log after Ctrl-C.
- **Secrets:** the image passphrase only goes to hdiutil on stdin. `IDB_PASSPHRASE` and
  `BACKUP_PASSWORD` are removed from the environment of child processes.

## 6. Testing
Last runs with both versions (2026-12-20), using the old bash runner `tests/run-tests.sh`:

| Run | Result |
|---|---|
| All suites against the Python version, plus `cross` (`.sh` ↔ Python on the same remote, staging and locks) | 60 / 60 |
| All suites against the `.sh` | 59 / 60. The `.sh` `stop_ticker` killed the progress subshell but not its `sleep`, which kept the import log's `tee` alive for up to `IDB_PROGRESS_SECS` after exit. Not fixed: the `.sh` was retired |

Earlier failures in the bash runner came from a `.DS_Store` that macOS wrote into the staging
folder during the run; the "nothing left locally" check now ignores it.

After the `.sh` was removed, the runner was ported to pytest (`uv run pytest`). The bash-only
parts were dropped: the `unit` suite that sourced the `.sh`, the `cross` suite and the bash
config-parity unit test.

| Run | Result |
|---|---|
| `uv run pytest -m "not integration"` (names, config parsing, rclone exit codes, locks, clean-up) | 18 passed |
| `uv run pytest` (unit + integration: backup, import, verify, checker, names, progress) | 46 passed, about 2 minutes |
| `uv run ruff check .` | clean |

## 7. Remaining
1. Real-world check: `list` and `verify <name>` against the real remote, then one real `backup`
   with the Python version. Backups made by the `.sh` must continue incrementally.
2. Tool name: decide it before the multi-remote work rewrites the messages (see
   [MASTER-PLAN.md](MASTER-PLAN.md)).
