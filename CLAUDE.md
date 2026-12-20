# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A macOS-only tool that backs up iPhones to Google Drive (via rclone) without keeping a copy on the Mac. Each iPhone's backup lives in an encrypted sparse-bundle disk image on Drive. Every run: download the image → mount → incremental `idevicebackup2` into it → check → unmount, compact, `fsck_hfs` → `rclone sync` the changed 64 MB bands → delete the local copy. `README.md` is the user-facing reference (commands, `IDB_*` settings, failure handling); `docs/MASTER-PLAN.md` indexes the specs, decisions and milestones.

## Python only, standard library only

- `iphone-gdrive-backup` (launcher, `#!/usr/bin/env -S python3 -I`) + the `idb/` package. Runtime code must use only the Python standard library (3.9+) and macOS system tools. Nothing is installed to run it.
- `pyproject.toml` and uv exist for development tooling only (pytest, ruff as dev dependencies; `package = false`). Don't add runtime dependencies.
- There was a bash version (`iphone-gdrive-backup.sh` + `backup_check.py`), retired on 2026-12-20. State it left behind must keep working: config file format, Keychain item (`iphone-gdrive-backup` / `image-passphrase`), staging layout, lock directories (`<staging>/<UDID>.lock/pid`), log names and Drive layout. Don't change these without a migration.
- The Python version hasn't done a real backup to Drive yet (milestone 1 in the master plan).

## idb/ layout

`cli.py` (commands, argument parsing, exit codes) → `workflow.py` (backup / verify / import of one device) built on `remote.py` (rclone: listing, lookup, `.incomplete` markers, download/upload), `image.py` (hdiutil: create/attach/detach/compact/fsck; passphrase goes through stdin, never argv), `device.py` (libimobiledevice), `job.py` (per-device lock, clean-up on exit or signal, progress ticker thread), `names.py` (Drive folder names), `config.py` (env > config file > defaults; `IDB_PASSPHRASE`/`IDB_CONFIG` are never read from the file), `run.py` (subprocess helpers; `child_env()` strips `IDB_PASSPHRASE`/`BACKUP_PASSWORD` from child processes), `checker.py` (backup content checker, used in-process via `run_check()` and standalone as `python3 -m idb.checker`).

## Rules the code depends on

- Drive is only modified during the final upload, from a cleanly unmounted image that passed its checks. Any failure before that leaves Drive unchanged and deletes the local copy.
- An interrupted upload keeps the local image with a `pending-upload` marker and leaves `<UDID>.incomplete` on Drive. `backup`/`resume` finish it first, and `mount` refuses to run while it's pending.
- A Drive that can't be reached is a fatal error. It must never be treated as "no backup yet".
- Drive folder names look like `<device name> (<marketing model>) [<UDID>].sparsebundle`, and the UDID inside the brackets is the key. Old `<UDID>.sparsebundle` names are still recognised and renamed. Two folders for one UDID cause a refusal. Users can match a backup by any case-insensitive part of its name.
- The tool never touches `~/Library/Application Support/MobileSync`.

## Testing and lint

```
uv run pytest                                   # everything (~2 min; integration tests need macOS + rclone)
uv run pytest -m "not integration"              # unit tests only (tests/test_idb.py, < 1 s)
uv run pytest tests/test_integration.py -k names   # selected tests by name
uv run ruff check .                             # lint (line length 120)
```

- Integration tests (`tests/test_integration.py`, harness in `tests/conftest.py`) run the real launcher. `World` builds an isolated setup per test in pytest's `tmp_path`: `tests/fake-bin/` (Python scripts) goes first on `PATH` and replaces `idevice_id`, `ideviceinfo` and `idevicebackup2`, which writes synthetic backups via `tests/make_backup.py`. It also wraps `rclone` and `ditto` to inject failures (`FAKE_FAIL`, `FAKE_UPLOAD_FAIL`, `FAKE_SLEEP`, `FAKE_ENC`, `FAKE_NAME`, `FAKE_UNFINISHED`, `FAKE_DITTO_*`). An rclone `local` remote stands in for Drive. hdiutil, encryption, fsck and mounting run for real.
- Nothing touches a real iPhone, Drive, the Keychain or the user's config.
- Each command a test runs is logged into its `tmp_path`, and pytest keeps the last three runs (path shown on failure).
- `World.clean()` ignores `.DS_Store`, because macOS writes one into the staging folder during runs.
