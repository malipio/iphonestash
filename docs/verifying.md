# Verifying backups

A backup you can't restore is worth nothing. The tool checks backups at two levels.

### Automatically, before every upload (`ISTASH_CHECK=1`, the default)

Each new backup is checked before it can replace the one on Drive:
- it must be complete: `Info.plist`, `Manifest.plist`, `Manifest.db` and `Status.plist` present, `SnapshotState = finished`, and it belongs to the expected iPhone
- the image's file system must pass `fsck_hfs`

If either check fails, nothing is uploaded and Drive keeps the previous backup.

### On demand: `verify`

```
iphonestash verify                      # every backup on Drive
iphonestash verify alex --sample all  # one backup, decrypt every file (slow)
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
iphonestash check ~/Library/Application\ Support/MobileSync/Backup/<UDID>
```

This runs the same content check on any backup folder, for example a Finder backup before you
`import` it. It needs Full Disk Access for the MobileSync folder. `import` itself also runs the
quick check before copying.

### What verification can't prove

- **Damage inside ordinary files** (photos, videos) that keeps their size is only detected by
  the MD5 check (step 1), not by the content check. MD5 catches damage on Drive or in transit,
  but not data the iPhone sent wrong in the first place.
- **The checker reads Apple's backup format itself**, based on public documentation of the
  format. So far it's tested on synthetic backups only; see [Testing](development.md). Run `verify` on
  your first real backup.
- **Only a real restore proves a backup completely.** Restoring to a spare iPhone now and then
  is the ultimate test.
