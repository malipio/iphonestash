# iphonestash

[![CI](https://github.com/malipio/iphonestash/actions/workflows/ci.yml/badge.svg)](https://github.com/malipio/iphonestash/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Back up your iPhones to the cloud or a NAS as encrypted disk images, with no copy kept on your Mac.**

```
iphonestash backup          # back up every connected iPhone
```

A Finder backup lives in `~/Library/Application Support/MobileSync` and takes as much space as the
phone itself, all the time. Moving that folder to cloud storage doesn't work well: the backup is tens
of thousands of small files, its database is edited in place, and sync clients either keep a full
local copy or corrupt it. iphonestash keeps each iPhone's backup in an encrypted disk image on an
[rclone](https://rclone.org) remote, and only the parts that change travel over the network.

## Features

- **Incremental backups, streamed:** the image is opened straight from the remote. Only what the
  backup reads is downloaded, and only the changed 64 MB bands are uploaded.
- **Encrypted at rest:** every backup is an AES-256 sparse-bundle disk image. The passphrase is kept
  in your login Keychain and never appears on a command line.
- **Checked before upload:** each new backup must be complete and pass a file system check, or
  nothing is uploaded.
- **`verify`:** opens a stored backup on the remote and checks it deeply: the file system, your iPhone
  backup password, the manifest, every file decrypted, and the MD5 of every band.
- **`import`:** moves an existing Finder backup to the remote, and later backups continue from it.
- **Browse and restore:** `mount` any backup, then restore it with `idevicebackup2` or Finder.
- **Several iPhones:** every connected iPhone, over USB or Wi-Fi, one after another. Each one is
  named on the remote after the phone and its model, e.g. `iPhone (iPhone 15 Pro) [<UDID>]`.
- **Any rclone remote:** Google Drive today; NAS shares (SMB/NFS) are
  [planned](docs/design/multi-remote-spec.md).

## Benefits

- **No full copy on your Mac.** Between runs the Mac holds nothing. During a run it holds the
  changed bands: about 10 GB for a 117 GB backup.
- **A failed run never damages the stored backup.** The remote changes only in the final upload,
  from an image that passed its checks. Unplugged phones, crashes, a full disk or a lost network all
  leave the previous backup as it was.
- **Easy to install and upgrade:** one `uv tool install`, plus rclone and libimobiledevice from
  Homebrew. No other Python packages are needed.
- **Standard backup format.** Inside the image is the same backup Finder makes, from the iPhone's
  own backup service, so it can be restored with Finder too.
- **Hands off your Finder backups.** iphonestash never touches the MobileSync folder.

## Requirements

- macOS (tested on 26.3 and 27.2)
- [uv](https://docs.astral.sh/uv/), which brings its own Python (or `python3` 3.9+ to run from a clone)
- [rclone](https://rclone.org) with a configured remote (Google Drive today)
- [libimobiledevice](https://libimobiledevice.org) for `idevicebackup2`
- enough space on the remote for each iPhone's backup
- each iPhone trusted by this Mac: connect it by USB once, unlock it and tap *Trust*

## How it works

```mermaid
flowchart LR
    remote[("rclone remote<br/>iPhoneBackups/name (model) [UDID].sparsebundle<br/>encrypted image, 64 MB bands")]
    phone(["iPhone<br/>USB or Wi-Fi"])
    subgraph mac ["Mac"]
        attach["Attach the image"]
        backup["idevicebackup2<br/>incremental backup"]
        check["Check<br/>complete backup, fsck_hfs"]
        clean["Delete the local cache"]
    end
    remote -->|"rclone nfsmount: read on demand"| attach
    attach --> backup
    phone --> backup
    backup --> check
    check -->|"rclone copy: changed bands only"| remote
    check --> clean
```

rclone mounts the image's folder with a cache that keeps every write local. The image is attached
on top, and `idevicebackup2` makes an incremental backup into it. After the completeness and file
system checks pass, the changed bands are uploaded and the local data is deleted. More detail is in
[How it works](docs/how-it-works.md).

## Quick start

1. Install the tools and iphonestash:
   ```
   brew install uv rclone libimobiledevice
   uv tool install git+https://github.com/malipio/iphonestash
   ```
   If the `iphonestash` command isn't found, run `uv tool update-shell` and open a new terminal.
   Upgrade later with `uv tool upgrade iphonestash`; see
   [Installing and upgrading](docs/usage.md#installing-and-upgrading).
2. Create an rclone remote, e.g. Google Drive: `rclone config` → `n` → type `drive`.
3. Set up iphonestash. It picks the remote and stores the image passphrase in your Keychain.
   Save the passphrase in your password manager too: it is the only key to your backups.
   ```
   iphonestash init
   ```
4. Turn on **Encrypt local backup** for each iPhone in Finder. Without it, iOS leaves passwords,
   Health and Wi-Fi data out of the backup.
5. Connect your iPhones and run:
   ```
   iphonestash backup
   ```

## Commands

| Command | What it does |
|---|---|
| `init` | Picks the rclone remote and stores the image passphrase |
| `devices` | Lists connected iPhones |
| `backup` | Backs up every connected iPhone (or the ones you name) |
| `list` | Lists the backups on the remote |
| `verify` | Checks stored backups thoroughly, or a backup folder on this Mac (`--local`) |
| `import FOLDER` | Moves an existing Finder backup to the remote |
| `mount` / `unmount` | Opens a backup read-only to browse or restore it |

Every command, option and setting is described in the [usage guide](docs/usage.md).

## Documentation

- [Usage](docs/usage.md): setup, commands and what happens when something goes wrong
- [Configuration](docs/configuration.md): `ISTASH_*` settings and backup names on the remote
- [Verifying backups](docs/verifying.md)
- [Importing, restoring and Finder compatibility](docs/restore-and-import.md)
- [Disk space, quotas and limitations](docs/disk-and-quota.md)
- [Troubleshooting](docs/troubleshooting.md)
- [How it works](docs/how-it-works.md)
- [Development and tests](docs/development.md)
- [Status and roadmap](docs/design/MASTER-PLAN.md)

## Written by AI

iphonestash's code, tests and documentation were written by
[Claude Code](https://claude.com/claude-code), Anthropic's coding agent, using the **Claude Opus 5.5**
model (`claude-opus-5-5`). Commits written with it carry a `Co-Authored-By: Claude Opus 5.5` line. A human
maintainer set the requirements, made the design decisions, reviewed the changes and ran the real
backups on real iPhones and Google Drive described in the docs.

Treat it like any other young backup tool: read the [design notes](docs/design/MASTER-PLAN.md), run
`verify`, and test a restore before you rely on it.

## License and disclaimer

MIT, see [LICENSE](LICENSE). iphonestash comes with no warranty: test a restore before you rely on
your backups. It isn't affiliated with or endorsed by Apple or Google.
