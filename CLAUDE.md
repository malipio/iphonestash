# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A macOS-only tool that backs up iPhones to Google Drive (via rclone) without keeping a copy on the Mac. Each iPhone's backup lives in an encrypted sparse-bundle disk image on Drive. Every run (default `ISTASH_MODE=stream`, `docs/design/streaming-spec.md`): `rclone nfsmount` the image's folder with a write-holding VFS cache → attach → incremental `idevicebackup2` into it → check → detach, `fsck_hfs` over the stream → stop rclone without uploading, check the Drive listing is unchanged → move the dirty bands out of the cache → `rclone copy --checksum` them → delete local data. `ISTASH_MODE=download` (and a device's first backup) works on a full local image instead: download → mount → backup → check → compact, `fsck_hfs` → `rclone sync`. `README.md` is the short GitHub front page (purpose, features, quick start); the user-facing reference is in `docs/` (`usage.md`: commands and failure handling, `configuration.md`: `ISTASH_*` settings, plus verifying, restore-and-import, disk-and-quota, troubleshooting, how-it-works, development); design specs live in `docs/design/`, indexed with decisions and milestones by `docs/design/MASTER-PLAN.md`.

`verify` (`docs/design/streamed-verify-spec.md`) streams the image read-only: `fsck_hfs` → mount → contents → MD5 of every band, as deep as `--depth image|index|files|full` says; `--local FOLDER` checks a folder on this Mac.

## Python, installed with uv

- The `ips/` package, installed with `uv tool install git+https://github.com/malipio/iphonestash` (entry point `iphonestash = "ips.cli:main"`, build backend hatchling). The `iphonestash` launcher (`#!/usr/bin/env -S python3 -I`) runs it straight from a clone. Python 3.9+.
- Runtime code uses only the standard library and macOS system tools today. A runtime dependency is allowed when it's worth it: declare it in `pyproject.toml` (uv installs it), and note that running from a clone then needs it too. pytest and ruff are dev dependencies.
- The version lives in `ips/__init__.py` (`__version__`, read by hatchling and by `iphonestash --version`). To release: bump it, commit, tag `vX.Y.Z`, push the tag; the release workflow checks the tag matches and creates the GitHub release. Users upgrade with `uv tool upgrade iphonestash` (docs/usage.md, "Installing and upgrading").
- There was a bash version (`iphone-gdrive-backup.sh` + `backup_check.py`), retired on 2026-12-20. State it left behind must keep working: config file format, Keychain item (`iphone-gdrive-backup` / `image-passphrase`), staging layout, lock directories (`<staging>/<UDID>.lock/pid`), log names and Drive layout. Don't change these without a migration.
- The tool was renamed from `iphone-gdrive-backup` to `iphonestash` on 2026-12-21, and its settings from `IDB_*` to `ISTASH_*`. The Keychain item, config path (`~/.config/iphone-gdrive-backup/config`), staging (`~/Library/Caches/iphone-gdrive-backup`) and logs (`~/Library/Logs/iphone-gdrive-backup`) deliberately keep the old name via `config.LEGACY_ID`; a unit test pins them.
- Real streamed backups to Drive done on 2026-12-20: an old iPhone 5 (1 GB, verified) and a big iPhone (117 GB, 9 GiB of changes, 34 min over USB). Milestone 1 still needs a `verify` of the big iPhone (streamed `verify` exists since 2027-01-02; its PASS/FAIL rules wait for evidence, milestone 1a3).

## ips/ layout

`cli.py` (commands, argument parsing, exit codes) → `workflow.py` (backup / verify / import of one device) built on `stream.py` (rclone NFS mount with a write-holding cache, dirty-band collection, disk guard, clean-up of stale mounts; read-only mounts and the band MD5 check for `verify`), `remote.py` (rclone: listing, lookup, `.incomplete` markers, download/upload), `image.py` (hdiutil: create/attach/detach/compact/fsck; passphrase goes through stdin, never argv), `device.py` (libimobiledevice), `job.py` (per-device lock, clean-up on exit or signal, progress ticker thread), `names.py` (Drive folder names), `config.py` (env > config file > defaults; `ISTASH_PASSPHRASE`/`ISTASH_CONFIG` are never read from the file), `stats.py` (run totals in `<log_dir>/stats.jsonl`, file history inside the image), `run.py` (subprocess helpers; `child_env()` strips `ISTASH_PASSPHRASE`/`BACKUP_PASSWORD` from child processes), `checker.py` (backup content checker, used in-process via `run_check()` and standalone as `python3 -m ips.checker`), `evidence.py` (what `verify` records about files that differ from the manifest), `crypto.py` (AES through macOS's CommonCrypto and ctypes).

## Rules the code depends on

- Drive is only modified during the final upload, from a cleanly unmounted image that passed its checks. Any failure before that leaves Drive unchanged and deletes the local copy.
- An interrupted upload keeps the local image with a `pending-upload` marker and leaves `<UDID>.incomplete` on Drive. `backup`/`resume` finish it first, and `mount` refuses to run while it's pending.
- A Drive that can't be reached is a fatal error. It must never be treated as "no backup yet".
- Drive folder names look like `<device name> (<marketing model>) [<UDID>].sparsebundle`, and the UDID inside the brackets is the key. Old `<UDID>.sparsebundle` names are still recognised and renamed. Two folders for one UDID cause a refusal. Users can match a backup by any case-insensitive part of its name.
- Statistics (`stats.py`) never fail a backup. The IDs of backed-up files (hashes of domain and path) aren't anonymous: they go only into the history inside the encrypted image, never into `stats.jsonl`, logs or error messages (so no `str(e)` of an `OSError` there).
- `verify` never writes to Drive (rclone `--read-only` and `hdiutil -readonly`). Names of backed-up files go only into `<report>.details.tsv` (0600), never on screen or into the report. A lost connection or a full disk must be reported as such, never as a damaged backup (`Stream.check()`, `crypto.TempFileError`).
- The PASS/FAIL rules of `checker.py` change only after the user has confirmed them (streamed-verify §5).
- The tool never touches `~/Library/Application Support/MobileSync`.
- Streamed runs: rclone must never upload by itself (`--vfs-write-back 87600h`); its cache is deleted before every mount. While a stream mount is up, the staging folder contains a live view of Drive, and deletions there reach Drive at once: delete staging folders only with `paths.remove_tree()` (it refuses if anything is mounted inside), and `Job.take_lock()` clears stale stream mounts/rclone from crashed runs first.
- Streamed runs don't need more disk than the bands they change: a watcher stops the backup when free space falls under `ISTASH_STREAM_RESERVE`; that failure, like any other before the upload, leaves Drive unchanged.

## Testing and lint

```
uv run pytest                                   # everything (~5 min; integration tests need macOS + rclone)
uv run pytest -m "not integration"              # unit tests only (tests/test_ips.py, < 1 s)
uv run pytest tests/test_integration.py -k names   # selected tests by name
uv run ruff check .                             # lint (line length 120)
```

- Integration tests (`tests/test_integration.py`, harness in `tests/conftest.py`) run the real launcher. `World` builds an isolated setup per test in pytest's `tmp_path`: `tests/fake-bin/` (Python scripts) goes first on `PATH` and replaces `idevice_id`, `ideviceinfo` and `idevicebackup2`, which writes synthetic backups via `tests/make_backup.py`. It also wraps `rclone` and `ditto` to inject failures (`FAKE_FAIL`, `FAKE_UPLOAD_FAIL`, `FAKE_SLEEP`, `FAKE_ENC`, `FAKE_NAME`, `FAKE_UNFINISHED`, `FAKE_DITTO_*`, `FAKE_BAD_MD5`, `FAKE_LOST_BAND`, `FAKE_NO_MD5`, `FAKE_MD5_SLEEP`). An rclone `local` remote stands in for Drive. hdiutil, encryption, fsck and mounting run for real.
- Nothing touches a real iPhone, Drive, the Keychain or the user's config.
- Each command a test runs is logged into its `tmp_path`, and pytest keeps the last three runs (path shown on failure).
- `World.clean()` ignores `.DS_Store`, because macOS writes one into the staging folder during runs.
