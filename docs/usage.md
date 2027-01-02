# Usage

Setup, every command, and what happens when a run fails.

## Requirements

- macOS. Tested on macOS 26.3 and 27.2.
- [uv](https://docs.astral.sh/uv/) to install iphonestash; it brings its own Python. (Running from
  a clone needs `python3` 3.9 or later instead, which comes with the Xcode Command Line Tools.)
- Homebrew packages:
  ```
  brew install uv libimobiledevice rclone
  ```
- A Google account with enough Drive storage. You need about the size of each iPhone's backup, plus some headroom (see [Disk space](disk-and-quota.md#disk-space-upload-size-and-quota)).
- Each iPhone must have **trusted** this Mac: connect it by USB once, unlock it and tap *Trust*.

## Installing and upgrading

**Install** the latest version from GitHub:
```
uv tool install git+https://github.com/malipio/iphonestash
```
This puts the `iphonestash` command in `~/.local/bin`. If it isn't found, run
`uv tool update-shell` and open a new terminal. To install a particular release instead, add its
tag, e.g. `git+https://github.com/malipio/iphonestash@v0.1.0`. Releases and their notes are on the
[Releases page](https://github.com/malipio/iphonestash/releases).

**Upgrade** between runs, not while a backup is running:
```
iphonestash --version                 # what you have now
uv tool upgrade iphonestash           # installed without a tag: moves to the latest version
uv tool install --force git+https://github.com/malipio/iphonestash@v0.2.0   # installed with a tag: name the new one
```
Upgrading changes only the program. Your config file, the passphrase in the Keychain, the logs and
the backups on the remote stay as they are, and a new version keeps working with them.

**Uninstall** with `uv tool uninstall iphonestash`. This also leaves the config, Keychain item,
logs and backups alone.

**Running from a clone** works too, without uv: `git clone https://github.com/malipio/iphonestash.git`
and run `./iphonestash` (or symlink it into your `PATH`); upgrade with `git pull`. If you switch
from a clone to `uv tool install`, remove the old symlink first so the two don't clash, e.g.
`rm "$(brew --prefix)/bin/iphonestash"`. To install a clone as the `iphonestash` command, e.g.
while changing the code, see [Development](development.md).

## Setup

1. **Create a Google Drive remote in rclone** (any name):
   ```
   rclone config
   ```
   Choose `n` (new remote), give it a name, storage type `drive`, and follow the browser login.
   rclone's default Google client ID is shared by all rclone users and is rate-limited. For faster
   transfers, rclone recommends [creating your own client ID](https://rclone.org/drive/#making-your-own-client-id).

2. **Initialise the tool:**
   ```
   iphonestash init                   # picks your Google Drive remote
   iphonestash init --remote myname   # or name it explicitly
   ```
   This:
   - picks the rclone remote: the one you name, otherwise your only Google Drive remote, otherwise it asks; and **saves it in the [config file](configuration.md#configuration)**
   - checks that the tools are installed, and shows your Drive quota
   - asks for the **image passphrase** and stores it in your login Keychain
   - excludes the temporary folder from Time Machine and Spotlight

   > ⚠️ **Also save the passphrase in your password manager.** It is the only key to the backups on
   > Drive: if this Mac (and its Keychain) is lost, the backups can't be opened without it.
   > Don't change it later. Existing images keep the passphrase they were created with.

3. **Turn on iPhone backup encryption** (recommended, once per iPhone). Without it, iOS leaves saved
   passwords, Health data, Wi-Fi settings and call history out of the backup. Either:
   - Finder → select the iPhone → tick **Encrypt local backup**, or
   - `idevicebackup2 -u <UDID> -i encryption on`

   This is separate from the image passphrase. The iPhone encrypts the backup data itself, and you
   will need this backup password to restore. `iphonestash devices` shows whether it
   is on for each phone.

## Usage

```
iphonestash <command> [args]
```

| Command | What it does |
|---|---|
| `init [--remote NAME]` | Picks the rclone remote and saves it in the config file, checks tools, stores the image passphrase in the Keychain. Run it again with `--remote` to switch remotes. |
| `devices` | Lists connected iPhones (USB and Wi-Fi): name, model (e.g. *iPhone 15 Pro*), iOS version, connection, encryption, UDID. |
| `backup [NAME\|UDID…]` | Attach → backup → upload → delete the local copy. Without arguments, backs up **every** connected iPhone, one after another. A name (any part of a backup's name, as in `list`) needs an existing backup on Drive; a new iPhone's first backup takes its UDID. |
| `list` | Lists backups on Drive by name: size, last upload time, whether an upload is incomplete or pending, UDID. |
| `resume [NAME\|UDID…]` | Finishes interrupted uploads. Without arguments: all pending uploads. |
| `import FOLDER [UDID]` | Moves an existing Finder backup folder to Drive. The next `backup` continues it incrementally. See [Moving an existing Finder backup](restore-and-import.md#moving-an-existing-finder-backup-to-the-remote). |
| `verify [--depth image\|index\|files\|full] [NAME\|UDID…]` | Checks backups on Drive without downloading them to the disk. Default: all backups, `full`: every file in them and the MD5 of every band. See [Verifying backups](verifying.md). |
| `verify [--depth …] --local FOLDER` | Checks a backup folder on this Mac (e.g. a Finder backup) the same way, without Drive. |
| `mount NAME\|UDID` | Downloads a backup and mounts it, to browse or restore it. Changes made there are **never** uploaded. |
| `unmount NAME\|UDID` | Unmounts and deletes the local copy. |
| `help` | Shows usage and the current settings. |

Examples:

```
iphonestash devices
iphonestash backup                               # all connected iPhones
iphonestash backup 00008130-0001234567890ABC     # one iPhone
iphonestash backup "15 pro"                      # one iPhone, by part of its backup's name
iphonestash verify alex --depth index            # check one backup, in minutes
RCLONE_BWLIMIT=5M iphonestash backup             # limit upload bandwidth
```

During a backup:
- Keep the iPhone **unlocked**. It may ask for its passcode to allow the backup.
- The Mac is kept awake with `caffeinate` while the tool runs.
- Each backup writes a log to `~/Library/Logs/iphone-gdrive-backup/<UDID>-<timestamp>.log`; `import` writes `<UDID>-import-<timestamp>.log`.
  Each log, and each `backup`, `resume`, `verify` and `import` run on screen, starts with a line like
  `iphonestash 0.1.0 (Python 3.13.1, macOS 27.2)`: include it when you report a problem.
- Each successful `backup` and `import` also records [statistics](how-it-works.md#statistics-and-file-history): totals in
  `stats.jsonl` next to the logs and, for `backup`, the list of changed files inside the encrypted image.

**Progress.** `backup` and `import` show numbered steps (`[1/5]` … `[5/5]`). Every step that can
take a while prints a progress line every 10 seconds (every 60 seconds when the output isn't a
terminal, e.g. a scheduled run; change it with `ISTASH_PROGRESS_SECS`):

```
15:02:11  [3/5] copying 31.0 GB into the image
15:02:21        copying: 3.4 GB of 31.0 GB (10%) · 345.2 MB/s · about 1m 20s left
15:03:52  [4/5] verifying the copy (checksum of every file on both sides)
15:04:02        verifying: 12000 of 48211 files (24%)
15:06:40  [5/5] uploading to Google Drive
2026/12/18 15:06:50 NOTICE:    1.2 GiB / 31.0 GiB, 4%, 21.3 MiB/s, ETA 23m50s
```

The upload and download lines come from rclone. Compacting and file system checks show elapsed
time. `verify` shows how many files it has decrypted and how many bands it has compared, with the speed
and the time left.

Wi-Fi backups work if the iPhone appears in `idevice_id -n`. That requires *Show this iPhone when
on Wi-Fi* to be enabled in Finder, and the phone and Mac on the same network. USB is faster and
more reliable.

## What happens when something goes wrong

The main rule: **Google Drive is only modified during the final upload, from a cleanly unmounted
image.**

| Situation | Result |
|---|---|
| New backup fails its check (incomplete backup, file system error) | **Not uploaded.** Local copy deleted, Drive keeps the previous backup. |
| Backup fails on the iPhone (unplugged, locked, error) | Local copy deleted. **Drive keeps the previous backup.** The tool exits with an error and points to the log. |
| Ctrl-C or crash while downloading or backing up | Image unmounted, stream mount stopped without uploading, local copy deleted, Drive unchanged. |
| Hard crash or power loss during a streamed run | Drive unchanged. The next command for that iPhone takes over the stale lock, stops the old rclone without uploading anything, and deletes its cache. |
| Disk runs low during a streamed run | Below `ISTASH_STREAM_RESERVE` the backup is stopped. Nothing is uploaded, Drive is unchanged, local data is deleted. Free some space and run `backup` again: it starts from the copy on Drive (no big download), only the iPhone backup itself is repeated. |
| The copy on Drive changed during a streamed run (another Mac, a manual change) | Nothing uploaded. Run `verify`. |
| Upload interrupted (network, sleep, Google's 750 GB/day upload limit) | The local image (or, streamed, the changed bands) is **kept** with a `pending-upload` marker, and Drive gets a `<UDID>.incomplete` marker. The next `backup` (or `resume`) finishes the upload first. |
| Drive has an `.incomplete` marker but this Mac has no pending upload (e.g. the upload was interrupted on another Mac) | `backup` refuses to use the possibly inconsistent image. Finish the upload on the other Mac, or set `ISTASH_FORCE=1`. |
| `verify` is stopped (Ctrl-C, low disk, rclone or the network fails) | Drive unchanged: the stream is read-only. The cache is deleted, the report so far is kept, and the error says that the check stopped, not that the backup is damaged. Run it again: it starts from the beginning. |
| Two runs for the same iPhone at once | The second run refuses to start (per-device lock; stale locks from crashed runs are taken over automatically). |
| Drive unreachable / not signed in | Fatal error. An unreachable Drive is never mistaken for "no backup yet", so an existing backup is never replaced by a new, empty one. |
| Not enough free disk space | Stops before downloading (streamed: less than `ISTASH_STREAM_RESERVE` free). |

Google Drive also keeps replaced and deleted files (old revisions and the trash) for about 30 days,
which is an extra safety net.
