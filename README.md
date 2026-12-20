# iphone-gdrive-backup

Back up iPhones to **Google Drive** without keeping a copy of the backup on the Mac.

Each iPhone gets its own **encrypted disk image** on Google Drive. On every run, the tool
attaches the image **streamed from Drive** (only the parts the backup touches are downloaded),
makes an incremental iPhone backup into it, checks it, uploads only the parts that changed and
deletes what it kept locally.

```
./iphone-gdrive-backup backup        # back up every connected iPhone
```

---

## Contents

- [Why it works this way](#why-it-works-this-way)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Setup](#setup)
- [Usage](#usage)
- [Backup names on Drive](#backup-names-on-drive)
- [Configuration](#configuration)
- [What happens when something goes wrong](#what-happens-when-something-goes-wrong)
- [Verifying backups](#verifying-backups)
- [Moving an existing Finder backup to Drive](#moving-an-existing-finder-backup-to-drive)
- [Restoring a backup](#restoring-a-backup)
- [Compatibility with Finder / MobileSync backups](#compatibility-with-finder--mobilesync-backups)
- [Disk space, upload size and Drive quota](#disk-space-upload-size-and-drive-quota)
- [Limitations and caveats](#limitations-and-caveats)
- [Testing](#testing)
- [Specs and master plan](docs/MASTER-PLAN.md)
- [Troubleshooting](#troubleshooting)

---

## Why it works this way

The obvious approaches don't work well:

| Approach | Problem |
|---|---|
| Finder backup straight to Google Drive | Not possible. Finder always backs up to `~/Library/Application Support/MobileSync/Backup`. |
| Symlink `MobileSync/Backup` into a Drive for desktop folder, **Mirror** mode | Works, but the full backup stays on the Mac all the time. |
| Same symlink, **Stream** mode | Risky. The backup index (`Manifest.db`) is a SQLite database edited in place, and Drive's on-demand placeholders can corrupt it. You also still need the full space while uploading. |
| Script Google Drive for desktop (add folder, back up, remove folder) | Not possible. Drive for desktop has no command-line interface. |
| Upload the backup folder as-is | Very slow. A backup is tens of thousands of small files, and Google Drive accepts only **about 2 new files per second**. |
| Upload a zip/7z each time | Re-uploads the whole backup every time. Compression barely helps: encrypted backups can't be compressed, and photos and videos already are. |

This tool avoids these problems:

- **[rclone](https://rclone.org)** talks to Google Drive directly, so Google Drive for desktop isn't needed.
- **[libimobiledevice](https://libimobiledevice.org)** (`idevicebackup2`) backs up the iPhone from the command line, into any folder.
- The backup lives inside an **encrypted sparse bundle disk image** (the format Time Machine uses). On disk it is a folder of 64 MB "band" files, so Drive sees a few thousand large files instead of tens of thousands of small ones. Only the bands that changed are uploaded.

## How it works

```
          Google Drive: iPhoneBackups/iPhone Alex (iPhone 15 Pro) [<UDID>].sparsebundle
                                   │                     ▲
                    1. ATTACH      │ download            │ upload changed bands   3. DETACH
                                   ▼                     │
   ~/Library/Caches/iphone-gdrive-backup/<UDID>/backup.sparsebundle  ──mount──►  …/<UDID>/mnt
                                                                                      ▲
                                                           2. BACKUP  idevicebackup2  │  iPhone (USB / Wi-Fi)
```

For each connected iPhone:

1. **Attach**
   - **Stream** the phone's image from Drive (the default, `IDB_MODE=stream`): rclone mounts the
     image's folder (`rclone nfsmount`), reads fetch only what is needed, and every change stays
     in a private local cache. rclone never uploads on its own. See
     [docs/streaming-spec.md](docs/streaming-spec.md).
   - Or, with `IDB_MODE=download`, download the whole image first (the old way).
   - On the first run, create a new encrypted image locally instead.
   - If the phone has been renamed, rename its folder on Drive first (see [Backup names](#backup-names-on-drive)).
   - Mount it at a private mount point that isn't shown in Finder.
2. **Backup**
   - `idevicebackup2` backs up the iPhone into the mounted image.
   - The first backup is full; later backups are incremental.
   - **Quick check:** the new backup must be complete (required files present, `SnapshotState = finished`, right iPhone). If not, nothing is uploaded.
3. **Detach**
   - Unmount the image.
   - Compact it, to free space left by deleted files (downloaded images only; a streamed run
     never compacts).
   - **File system check** (`fsck_hfs`). If it fails, nothing is uploaded.
   - Streamed: stop rclone without uploading, make sure the copy on Drive hasn't changed during
     the run, and take the changed bands out of the cache.
   - Upload the changed bands (`rclone copy --checksum` of the changed bands, or `rclone sync`
     of a downloaded image). rclone checks each uploaded file with MD5.
   - Delete the local copy.

What the tool does not do:

- It **never touches** `~/Library/Application Support/MobileSync`, so it doesn't need Full Disk Access.
- It never puts the image passphrase on the command line. The passphrase goes to `hdiutil` through stdin.

## Requirements

- macOS. Tested on macOS 26.3 and 27.2.
- `python3` 3.9 or later (comes with the Xcode Command Line Tools). The tool uses only the Python
  standard library and the built-in `/usr/bin/openssl`; nothing is installed with `pip`.
- **The launcher and its code, kept together:** `iphone-gdrive-backup` and the `idb/` folder next
  to it. Clone or copy the whole folder; symlinking the launcher into your `PATH` works too.
- Homebrew packages:
  ```
  brew install libimobiledevice rclone
  ```
- A Google account with enough Drive storage. You need about the size of each iPhone's backup, plus some headroom (see [Disk space](#disk-space-upload-size-and-drive-quota)).
- Each iPhone must have **trusted** this Mac: connect it by USB once, unlock it and tap *Trust*.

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
   ./iphone-gdrive-backup init                   # picks your Google Drive remote
   ./iphone-gdrive-backup init --remote myname   # or name it explicitly
   ```
   This:
   - picks the rclone remote: the one you name, otherwise your only Google Drive remote, otherwise it asks; and **saves it in the [config file](#configuration)**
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
   will need this backup password to restore. `./iphone-gdrive-backup devices` shows whether it
   is on for each phone.

## Usage

```
./iphone-gdrive-backup <command> [args]
```

| Command | What it does |
|---|---|
| `init [--remote NAME]` | Picks the rclone remote and saves it in the config file, checks tools, stores the image passphrase in the Keychain. Run it again with `--remote` to switch remotes. |
| `devices` | Lists connected iPhones (USB and Wi-Fi): name, model (e.g. *iPhone 15 Pro*), iOS version, connection, encryption, UDID. |
| `backup [UDID…]` | Attach → backup → upload → delete the local copy. Without arguments, backs up **every** connected iPhone, one after another. |
| `list` | Lists backups on Drive by name: size, last upload time, whether an upload is incomplete or pending, UDID. |
| `resume [NAME\|UDID…]` | Finishes interrupted uploads. Without arguments: all pending uploads. |
| `import FOLDER [UDID]` | Moves an existing Finder backup folder to Drive. The next `backup` continues it incrementally. See [Moving an existing Finder backup](#moving-an-existing-finder-backup-to-drive). |
| `verify [--sample N\|all] [NAME\|UDID…]` | Downloads backups from Drive and checks them thoroughly. Default: all backups. See [Verifying backups](#verifying-backups). |
| `check FOLDER [--sample N\|all]` | Checks a backup folder on this Mac (e.g. a Finder backup) the same way, without Drive. |
| `mount NAME\|UDID` | Downloads a backup and mounts it, to browse or restore it. Changes made there are **never** uploaded. |
| `unmount NAME\|UDID` | Unmounts and deletes the local copy. |
| `help` | Shows usage and the current settings. |

Examples:

```
./iphone-gdrive-backup devices
./iphone-gdrive-backup backup                               # all connected iPhones
./iphone-gdrive-backup backup 00008130-0001234567890ABC     # one iPhone
RCLONE_BWLIMIT=5M ./iphone-gdrive-backup backup             # limit upload bandwidth
```

During a backup:
- Keep the iPhone **unlocked**. It may ask for its passcode to allow the backup.
- The Mac is kept awake with `caffeinate` while the tool runs.
- Each backup writes a log to `~/Library/Logs/iphone-gdrive-backup/<UDID>-<timestamp>.log`; `import` writes `<UDID>-import-<timestamp>.log`.

**Progress.** `backup` and `import` show numbered steps (`[1/5]` … `[5/5]`). Every step that can
take a while prints a progress line every 10 seconds (every 60 seconds when the output isn't a
terminal, e.g. a scheduled run; change it with `IDB_PROGRESS_SECS`):

```
15:02:11  [3/5] copying 31.0 GB into the image
15:02:21        copying: 3.4 GB of 31.0 GB (10%) · 345.2 MB/s · about 1m 20s left
15:03:52  [4/5] verifying the copy (checksum of every file on both sides)
15:04:02        verifying: 12000 of 48211 files (24%)
15:06:40  [5/5] uploading to Google Drive
2026/12/18 15:06:50 NOTICE:    1.2 GiB / 31.0 GiB, 4%, 21.3 MiB/s, ETA 23m50s
```

The upload and download lines come from rclone. Compacting and file system checks show elapsed
time, and `verify`'s content check shows how many files it has checked or decrypted.

Wi-Fi backups work if the iPhone appears in `idevice_id -n`. That requires *Show this iPhone when
on Wi-Fi* to be enabled in Finder, and the phone and Mac on the same network. USB is faster and
more reliable.

## Backup names on Drive

Each iPhone's backup is a folder on Drive named after the phone:

```
iPhoneBackups/
  iPhone Alex (iPhone 15 Pro) [00008130-0001234567890ABC].sparsebundle
  Work iPhone (iPhone 16 Pro) [00008140-000A1B2C3D4E5F60].sparsebundle
```

- **Name:** the phone's own name (Settings → General → About → Name), with characters that are unsafe in folder names removed.
- **Model:** the marketing name, from macOS's built-in device database (`iPhone16,1` → *iPhone 15 Pro*), so new models are named correctly after macOS updates. Unknown models keep the code.
- **`[UDID]`:** the phone's unique ID. This is what the tool uses to find a phone's backup, so two phones with the same name never mix.

If you **rename a phone**, the next `backup` renames its folder on Drive. This is a server-side
rename: nothing is re-uploaded. Folders from older versions of this tool, named just
`<UDID>.sparsebundle`, are renamed the same way.

Commands that take a backup (`mount`, `unmount`, `verify`, `resume`) accept **any unique part of
its name**, case-insensitive, instead of the UDID:

```
./iphone-gdrive-backup verify alex
./iphone-gdrive-backup mount "15 pro"
```

If the text matches several backups, the tool lists them and asks you to be more specific.

Your own files on the Mac stay keyed by UDID: the temporary copy in `IDB_STAGING` and the logs.

## Configuration

Settings come from, highest priority first:
1. **Environment variables**, e.g. `IDB_KEEP_LOCAL=1 ./iphone-gdrive-backup backup`
2. **The config file** `~/.config/iphone-gdrive-backup/config` (or the file named by `IDB_CONFIG`)
3. The defaults below

`init` writes `IDB_REMOTE` to the config file. You can add any other `IDB_*` setting there, one per line:

```
# ~/.config/iphone-gdrive-backup/config
IDB_REMOTE=gdrive
IDB_STAGING=/Volumes/External/iphone-staging   # comments are allowed
IDB_VERIFY_SAMPLE="200"
```

`IDB_PASSPHRASE` is never read from the file. The image passphrase belongs in the Keychain.

| Variable | Default | Meaning |
|---|---|---|
| `IDB_CONFIG` | `~/.config/iphone-gdrive-backup/config` | Config file location (environment only). |

| `IDB_REMOTE` | `gdrive` | rclone remote name. Set by `init`. |
| `IDB_REMOTE_DIR` | `iPhoneBackups` | Folder on Google Drive. |
| `IDB_STAGING` | `~/Library/Caches/iphone-gdrive-backup` | Where the temporary local image is kept during a run. Point it at an external disk if the internal one is short on space. |
| `IDB_LOG_DIR` | `~/Library/Logs/iphone-gdrive-backup` | Backup logs. |
| `IDB_MODE` | `stream` | `stream` = attach the image streamed from Drive and upload only the changed bands. `download` = download the whole image first (needs its full size on disk; compacts it). |
| `IDB_STREAM_LIMIT` | `32G` | Streamed runs: soft limit for local disk use. Above it the run warns once and goes on. Also caps rclone's cache of bands that were only read. |
| `IDB_STREAM_RESERVE` | `2G` | Streamed runs: free space that is never used. A run refuses to start with less, and stops cleanly (nothing uploaded, Drive unchanged) if free space falls under it. |
| `IDB_KEEP_LOCAL` | `0` | `1` = keep the local image after upload. The next run then skips most of the download (it is a fast `rclone sync`), at the cost of disk space. |
| `IDB_COMPACT` | `1` | `1` = compact the image before upload (downloaded images only). |
| `IDB_FORCE` | `0` | `1` = ignore the free-space check and the "incomplete upload" marker. |
| `IDB_IMAGE_SIZE` | `1t` | Maximum size of a **new** image. It is sparse, so it only uses what is written. |
| `IDB_BAND_MB` | `64` | Band size of a **new** image. Bigger means fewer files on Drive but larger uploads per change. |
| `IDB_CHECK` | `1` | `1` = check every new backup (completeness + file system) before uploading it. |
| `IDB_VERIFY_SAMPLE` | `100` | Files `verify`/`check` read or decrypt as a content test: a number, or `all`. |
| `IDB_PROGRESS_SECS` | `10` (`60` when not a terminal) | Seconds between progress lines. |
| `BACKUP_PASSWORD` | (asked) | iPhone backup password for `verify`/`check` of encrypted backups. Also used by `idevicebackup2`. |
| `IDB_PASSPHRASE` | (Keychain) | Image passphrase. Intended for testing; normally use the Keychain. |
| `RCLONE_*` | | Any rclone flag, e.g. `RCLONE_BWLIMIT=10M`, `RCLONE_TRANSFERS=8`. |

## What happens when something goes wrong

The main rule: **Google Drive is only modified during the final upload, from a cleanly unmounted
image.**

| Situation | Result |
|---|---|
| New backup fails its check (incomplete backup, file system error) | **Not uploaded.** Local copy deleted, Drive keeps the previous backup. |
| Backup fails on the iPhone (unplugged, locked, error) | Local copy deleted. **Drive keeps the previous backup.** The tool exits with an error and points to the log. |
| Ctrl-C or crash while downloading or backing up | Image unmounted, stream mount stopped without uploading, local copy deleted, Drive unchanged. |
| Hard crash or power loss during a streamed run | Drive unchanged. The next command for that iPhone takes over the stale lock, stops the old rclone without uploading anything, and deletes its cache. |
| Disk runs low during a streamed run | Below `IDB_STREAM_RESERVE` the backup is stopped. Nothing is uploaded, Drive is unchanged, local data is deleted. Free some space and run `backup` again: it starts from the copy on Drive (no big download), only the iPhone backup itself is repeated. |
| The copy on Drive changed during a streamed run (another Mac, a manual change) | Nothing uploaded. Run `verify`. |
| Upload interrupted (network, sleep, Google's 750 GB/day upload limit) | The local image (or, streamed, the changed bands) is **kept** with a `pending-upload` marker, and Drive gets a `<UDID>.incomplete` marker. The next `backup` (or `resume`) finishes the upload first. |
| Drive has an `.incomplete` marker but this Mac has no pending upload (e.g. the upload was interrupted on another Mac) | `backup` refuses to use the possibly inconsistent image. Finish the upload on the other Mac, or set `IDB_FORCE=1`. |
| Two runs for the same iPhone at once | The second run refuses to start (per-device lock; stale locks from crashed runs are taken over automatically). |
| Drive unreachable / not signed in | Fatal error. An unreachable Drive is never mistaken for "no backup yet", so an existing backup is never replaced by a new, empty one. |
| Not enough free disk space | Stops before downloading (streamed: less than `IDB_STREAM_RESERVE` free). |

Google Drive also keeps replaced and deleted files (old revisions and the trash) for about 30 days,
which is an extra safety net.

## Verifying backups

A backup you can't restore is worth nothing. The tool checks backups at two levels.

### Automatically, before every upload (`IDB_CHECK=1`, the default)

Each new backup is checked before it can replace the one on Drive:
- it must be complete: `Info.plist`, `Manifest.plist`, `Manifest.db` and `Status.plist` present, `SnapshotState = finished`, and it belongs to the expected iPhone
- the image's file system must pass `fsck_hfs`

If either check fails, nothing is uploaded and Drive keeps the previous backup.

### On demand: `verify`

```
./iphone-gdrive-backup verify                      # every backup on Drive
./iphone-gdrive-backup verify alex --sample all  # one backup, decrypt every file (slow)
```

`verify` downloads the backup the way a restore would, checks it in four steps, then deletes the
local copy:

| Step | What is checked | What it catches |
|---|---|---|
| 1. Download | rclone compares every band with **Google Drive's MD5 checksum** | Damage on Drive or in transit |
| 2. Image | The encrypted image opens with your passphrase; **`fsck_hfs`** checks the file system | Wrong or lost passphrase, damaged image |
| 3. Mount | Mounted **read-only**, so the check can't change anything | |
| 4. Contents | The content check (below) | Incomplete or damaged backup, wrong password |

The content check (`idb/checker.py`):
- **Completeness:** required files present, `SnapshotState = finished`, correct iPhone; shows device, iOS version and backup date.
- **Password** (encrypted backups): unlocks the backup's keybag with your **iPhone backup password**. This proves the password you have actually opens the backup, which you'll need for any restore.
- **Manifest:** decrypts `Manifest.db` (the index of every file in the backup) and runs SQLite's integrity check on it.
- **Every file listed in the manifest** must exist, with the size the manifest expects.
- **Sample files:** decrypts (or reads) a random sample, 100 by default, about half of them databases and plists. Each must decrypt to exactly the expected size, and **sampled databases must pass SQLite's integrity check**. `--sample all` checks every file. That's thorough but slow (each file needs several `openssl` calls); expect hours for a full phone.

For encrypted backups, `verify` asks for the iPhone backup password. Press Enter to skip, which
checks everything except decryption, or set `BACKUP_PASSWORD`. The password is passed to the
checker through stdin, never on the command line.

Each run saves a report to `~/Library/Logs/iphone-gdrive-backup/<UDID>-verify-<timestamp>.log`.
The tool exits non-zero if any backup fails, so it can run from a schedule.

**Results:** `OK` = passed, `INFO` = for your information, `WARN` = worth a look but not
necessarily a problem (e.g. an app database that was already damaged on the iPhone),
`FAIL` = the backup is damaged or can't be opened.

### Checking a backup folder on this Mac: `check`

```
./iphone-gdrive-backup check ~/Library/Application\ Support/MobileSync/Backup/<UDID>
```

This runs the same content check on any backup folder, for example a Finder backup before you
`import` it. It needs Full Disk Access for the MobileSync folder. `import` itself also runs the
quick check before copying.

### What verification can't prove

- **Damage inside ordinary files** (photos, videos) that keeps their size is only detected by
  the MD5 check (step 1), not by the content check. MD5 catches damage on Drive or in transit,
  but not data the iPhone sent wrong in the first place.
- **The checker reads Apple's backup format itself**, based on public documentation of the
  format. So far it's tested on synthetic backups only; see [Testing](#testing). Run `verify` on
  your first real backup.
- **Only a real restore proves a backup completely.** Restoring to a spare iPhone now and then
  is the ultimate test.

## Moving an existing Finder backup to Drive

If you already have a Finder backup, import it instead of starting from scratch. The next
`backup` then continues from it incrementally instead of making a new full backup.

1. **Make sure the Finder backup is complete and recent.** Let a Finder backup finish without
   errors. The tool refuses a backup that is still in progress (one with a `Snapshot` folder).
2. **Give your terminal access to the backup**, either:
   - **Full Disk Access** (System Settings → Privacy & Security → Full Disk Access → your terminal app, then restart it), then use the path directly:
     ```
     ./iphone-gdrive-backup import ~/Library/Application\ Support/MobileSync/Backup/<UDID>
     ```
   - **or** copy the backup out with Finder (Finder → iPhone → *Manage Backups…* → right-click → *Show in Finder* → copy the folder, e.g. to `~/Desktop`), then:
     ```
     ./iphone-gdrive-backup import ~/Desktop/<UDID>
     ```
     This needs disk space for the copy. The UDID is read from the backup's `Info.plist`, so the folder may be renamed.
3. **Run a normal backup** with the iPhone connected:
   ```
   ./iphone-gdrive-backup backup
   ```
   The log should say `Incremental backup mode.`
4. **Delete the Finder backup** once you're happy (ideally after a test restore): Finder → *Manage Backups…* → *Delete*.

What `import` does:
- checks that the folder is a complete backup and reads the UDID, name and model from `Info.plist`
- refuses if Drive already has a backup for that UDID, because importing would **replace** it (set `IDB_FORCE=1` to replace it anyway)
- creates a new encrypted image and copies the backup into it with `ditto`, showing progress
- **checks the copy** with `rclone check` (MD5 of every file on both sides, plus missing or extra files) and uploads nothing if anything differs; differences are listed by file name
- writes everything it prints to `~/Library/Logs/iphone-gdrive-backup/<UDID>-import-<timestamp>.log`
- uploads the image and deletes the temporary local copy
- only reads the source folder: the Finder backup is never modified or deleted

You need temporary free space of about the backup's size, plus the copy's size if you copied the
backup out of MobileSync first.

## Restoring a backup

1. Download and mount the backup:
   ```
   ./iphone-gdrive-backup list                 # find the backup
   ./iphone-gdrive-backup mount alex         # any unique part of its name, or the UDID
   ```
   The backup folder is now at
   `~/Library/Caches/iphone-gdrive-backup/<UDID>/mnt/<UDID>`.

2. Restore it, either:

   **a) with idevicebackup2.** The target iPhone must be connected by USB. It can be a different
   (new) iPhone, and *Find My* must be turned off on it.
   ```
   idevicebackup2 -u <TARGET-UDID> -s <BACKUP-UDID> -i restore --system --settings \
       ~/Library/Caches/iphone-gdrive-backup/<BACKUP-UDID>/mnt
   ```
   `-i` asks for the iPhone backup password if the backup is encrypted.

   **b) with Finder**
   - Copy the `<UDID>` folder from the mount into `~/Library/Application Support/MobileSync/Backup/`. Your terminal needs Full Disk Access for this, or drag it in Finder.
   - In Finder, select the iPhone and click **Restore Backup…**.
   - See [Compatibility](#compatibility-with-finder--mobilesync-backups) below.

3. Clean up:
   ```
   ./iphone-gdrive-backup unmount alex
   ```

## Compatibility with Finder / MobileSync backups

**Short answer: the backup itself is the same format as a Finder backup. It is stored differently.**

### What is the same

- **Same backup protocol and data.** Finder and `idevicebackup2` both use the iPhone's own backup
  service (`com.apple.mobilebackup2`). The **iPhone** decides what goes into the backup and produces
  the files; the Mac only stores them. So the content is the same as what Finder would get.
- **Same folder layout.** The `<UDID>` folder inside the image has the same structure as
  `MobileSync/Backup/<UDID>`: `Info.plist`, `Manifest.plist`, `Manifest.db`, `Status.plist`, and the
  `00`…`ff` subfolders with files named by hash.
- **Same `Info.plist` fields.** `idevicebackup2` deliberately mimics iTunes/Finder and writes the
  same keys (device name, serial number, IMEI, installed applications, `iTunes Files`, `iTunes Settings`, …).
- **Same encryption.** iPhone backup encryption is a setting on the phone. A phone with *Encrypt
  local backup* on produces encrypted backups for both tools, with the same password.
- **Same exclusions.** Neither includes app binaries (they are re-downloaded from the App Store on
  restore) or data already in iCloud (e.g. iCloud Photos, Messages in iCloud).

### What is different

| | Finder (MobileSync) | This tool |
|---|---|---|
| Location | `~/Library/Application Support/MobileSync/Backup/<UDID>` | Inside an encrypted disk image on Google Drive: `iPhoneBackups/<name> (<model>) [<UDID>].sparsebundle` → `/<UDID>` |
| Visible in Finder's *Manage Backups* / *Restore Backup* | Yes | **No**, until you copy the folder into MobileSync (see [Restoring](#restoring-a-backup)) |
| Extra encryption layer | No | Yes, the AES-256 disk image (image passphrase), on top of the optional iPhone backup encryption |
| How the backup is made | Finder / Apple's device service | `idevicebackup2` (libimobiledevice, open source). It emulates the iTunes/Finder side, so Apple-specific metadata may differ slightly (e.g. the `iTunes Version` value). |
| Lives on the Mac | Always (full size) | Only during a run |
| Automatic backup on connect / Wi-Fi sync | Yes (Finder setting) | No. Run the tool yourself (or schedule it) |

### Practical consequences

- **Restoring with `idevicebackup2`** is the native path and doesn't need MobileSync at all.
- **Restoring with Finder** works by copying the `<UDID>` folder into `MobileSync/Backup/`. Finder
  then lists it like its own backup. This is the usual way people move backups between Macs, and
  libimobiledevice backups are generally accepted by Finder. **It hasn't been tested with this
  tool yet**: do a test restore before you rely on it.
- **Moving an existing Finder backup to Drive** works with the `import` command (see
  [Moving an existing Finder backup](#moving-an-existing-finder-backup-to-drive)). After that, `idevicebackup2`
  continues from it incrementally. This was tested with a mock Finder backup, not yet with a real one.
- **Finder and the tool don't conflict.** They keep separate copies, and you can use both.

## Disk space, upload size and Drive quota

- **Local disk during a streamed run (the default):** the bands the backup changes, plus a small
  cache of what it read. A 117 GB image with 9.7 GB of changes needed 10 GB. Soft limit
  `IDB_STREAM_LIMIT` (32G): above it you get a warning. If free space falls under
  `IDB_STREAM_RESERVE` (2G), the run stops cleanly: nothing is uploaded, Drive is unchanged, the
  local data is deleted, and the next run starts again normally.
- **Local disk with `IDB_MODE=download` and for the first backup:** about the size of the
  iPhone's backup, which is roughly the phone's *used* storage minus iCloud-only data and apps.
  The tool estimates it from the phone and refuses to start if there isn't enough free space. Use
  `IDB_STAGING=/Volumes/<external>/…` to use an external disk instead.
- **Local disk between runs:** nothing (unless `IDB_KEEP_LOCAL=1`).
- **First upload:** the full backup.
- **Later uploads:** only the 64 MB bands that changed. A small change still uploads at least one
  whole band; new photos and videos, message databases and `Manifest.db` make up most of a
  typical incremental upload.
- **Download on every run:** streamed, only what the backup reads plus the bands it changes
  (0.6 GB for a 117 GB image). With `IDB_MODE=download`, the whole image.
- **Drive quota:** the image size, plus Drive's 30-day revisions and trash for replaced bands.
- **Google limits:** ~750 GB upload per day per account (the tool stops cleanly and resumes
  later), and ~2 new files per second (not a problem with 64 MB bands).

## Limitations and caveats

- **Not tested end to end against real Google Drive and a real iPhone backup yet.** See [Testing](#testing).
  Do a first backup, run `verify` with your backup password, and ideally do a test restore before
  relying on it.
- **Google Drive for desktop in *Mirror* mode** would download the `iPhoneBackups` folder to the
  Mac, which defeats the purpose. Use *Stream* mode, or keep Drive for desktop out of this
  folder. rclone doesn't need Drive for desktop at all.
- **`hdiutil` is deprecated as of macOS 26/27** in favour of `diskutil image`. It still works
  (the tool hides the deprecation notices), but a future macOS may require switching to
  `diskutil image`.
- **One passphrase for all images,** stored in the login Keychain. Losing it means losing the
  backups.
- **Sparse images only shrink when compacted.** Streamed runs never compact. Run a backup with
  `IDB_MODE=download` now and then (it compacts; turn that off with `IDB_COMPACT=0` if it ever
  causes problems).
- **No automatic schedule yet.** Run it yourself, or add a `launchd` job (e.g. nightly, or when
  the iPhone is connected).
- **Not visible in Finder.** Showing Drive backups in Finder's *Manage Backups* / *Restore Backup*
  (streamed, read-only) is specified in [docs/finder-bridge-spec.md](docs/finder-bridge-spec.md),
  but not built yet.
- **Backups are one rolling copy per iPhone,** not a series of dated snapshots. Older versions
  exist only through Drive's 30-day revision history.

## Testing

Development tooling is managed with [uv](https://docs.astral.sh/uv/) (`brew install uv`). uv is
only needed for the tests and the linter: it installs `pytest` and `ruff` into a local `.venv`.
The tool itself needs nothing beyond `python3`.

```
uv run pytest                          # everything (about 2 minutes)
uv run pytest -m "not integration"     # unit tests only (under a second)
uv run pytest -k "names or verify"     # only tests whose names match
uv run ruff check .                    # lint
```

The tests don't touch a real iPhone, Google Drive, your Keychain or your config file:

- **`tests/fake-bin/`** replaces `idevice_id`, `ideviceinfo` and `idevicebackup2`. The fake
  `idevicebackup2` writes realistic synthetic backups made by `tests/make_backup.py`, plain or
  encrypted in Apple's format, and keeps a reference copy to compare against. Wrappers around
  `rclone` and `ditto` can simulate an upload that fails halfway, or a copy that comes out wrong.
- **An rclone `local` remote** in each test's temporary folder stands in for Google Drive.
- **Everything else runs for real:** disk images, encryption, compaction, `fsck_hfs`, mounting,
  syncing, locking and recovery.

After each successful backup, the tests download the image, mount it and compare it
byte-for-byte with what the fake iPhone produced. pytest keeps the temporary folders of its last
three runs, including a log of every command a test ran; a failure shows the folder's path.

| Area | What it covers |
|---|---|
| Unit (18, `tests/test_idb.py`) | Folder names (name + marketing model + UDID, unsafe characters, unknown models, old UDID-only names); config file parsing and priority; rclone exit codes (an unreachable Drive is fatal); locks; clean-up after a failure |
| Backup (6) | First and incremental backup; phone-side failure (Drive unchanged); interrupted upload + `resume`; `mount` refused while an upload is pending; foreign `.incomplete` marker; Ctrl-C mid-backup (exit 130, unmounted, local copy deleted, Drive unchanged); live and stale locks |
| Import (2) | Unfinished Finder backup refused; unreadable folder; import under a readable name; Finder backup left unchanged; second import refused; image identical to the Finder backup; next backup continues incrementally and takes the phone's name |
| Verify (2) | Checks before upload; `verify` with password (everything decrypted, databases checked), without password, with a wrong password; unfinished backup **not uploaded**; damaged image on Drive detected; unknown backup |
| Checker (12) | The content check against damaged backups: wrong password, another iPhone's backup, missing file, truncated file, damaged database inside an encrypted file, damaged `Manifest.db` (plain and encrypted), unfinished backup, missing `Info.plist`; progress output |
| Names (2) | Old UDID-only folder renamed; phone renamed → folder renamed (still one folder); `list` shows names; `mount`/`unmount`/`verify` by part of the name; ambiguous and unknown names; two folders for one iPhone refused |
| Progress (4) | Numbered steps in `import` and `backup`; progress lines while copying; verification result shown; import log written; a copy that differs from the source is caught (nothing uploaded); Ctrl-C while copying (exit 130, no processes left behind, clean-up still logged) |

**Last run (2026-12-20): 46 passed, 0 failed.** `ruff check` passes.

The checker's decryption was tested against synthetic encrypted backups that follow Apple's
format: a keybag with class keys wrapped by a key derived from the password (PBKDF2-SHA256, then
PBKDF2-SHA1), RFC 3394-wrapped per-file keys, and AES-256-CBC files. The key unwrapping was also
checked against the official RFC 3394 test vector.

`devices` was checked against a real connected iPhone (iOS 26.6.2). **A real backup to Google Drive,
and a real encrypted backup, haven't been tested yet** with this version of the tool.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `rclone remote '…:' not found` | Run `./iphone-gdrive-backup init --remote <name>`. `rclone listremotes` shows the names. |
| `image passphrase not found in the Keychain` | Run `./iphone-gdrive-backup init`. |
| `cannot talk to <UDID> — unlock the iPhone and tap 'Trust'` | Unlock the phone, accept the *Trust* prompt, or run `idevicepair -u <UDID> pair`. |
| `not enough free space` | Free space, or set `IDB_STAGING` to an external disk. |
| `the Drive copy is marked incomplete` | Run `resume` on the Mac that was uploading; otherwise `IDB_FORCE=1`. |
| `'…' matches several backups` | Use a longer part of the name, or the UDID (`list` shows both). |
| `Google Drive has 2 backup folders for <UDID>` | Two folders on Drive belong to the same iPhone (e.g. one copied by hand). Keep the right one and delete the other. |
| `<UDID> is busy` | Another run is in progress for that iPhone. Wait for it to finish. |
| `image is mounted by 'mount'` | Run `./iphone-gdrive-backup unmount <UDID>` first. |
| `import`: `cannot read …/Info.plist` | Give your terminal Full Disk Access, or copy the backup out with Finder first. |
| `import`: `Google Drive already has a backup` | Importing would replace it. Use `IDB_FORCE=1` only if that's what you want. |
| `the new backup failed its check — NOT uploaded` | See the log. Usually the backup was interrupted; run `backup` again. |
| `file system check FAILED` (`verify`) | The image on Drive is damaged. Make a new backup as soon as possible: `backup` downloads the image, so delete the damaged one on Drive first (`rclone purge "<remote>:iPhoneBackups/<name> (<model>) [<UDID>].sparsebundle"`; `list` shows the name), then run `backup`. |
| `wrong backup password` | This is the **iPhone** backup password (set in Finder), not the image passphrase. |
| `compacting the image failed` | Retry with `IDB_COMPACT=0`. |
| Backup failed | Read the log in `~/Library/Logs/iphone-gdrive-backup/`. Common causes: phone locked, cable disconnected, phone asked for its passcode and nobody entered it. |
| Slow uploads / `rateLimitExceeded` | Create your own Google client ID for rclone (see [Setup](#setup)); limit bandwidth with `RCLONE_BWLIMIT`. |
