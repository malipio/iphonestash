# Verifying backups

A backup you can't restore is worth nothing. The tool checks backups at two levels.

### Automatically, before every upload (`ISTASH_CHECK=1`, the default)

Each new backup is checked before it can replace the one on Drive:
- it must be complete: `Info.plist`, `Manifest.plist`, `Manifest.db` and `Status.plist` present, `SnapshotState = finished`, and it belongs to the expected iPhone
- the image's file system must pass `fsck_hfs`

If either check fails, nothing is uploaded and Drive keeps the previous backup.

### On demand: `verify`

```
iphonestash verify                            # every backup on Drive, everything
iphonestash verify alex --depth index         # one backup, in minutes
iphonestash verify --local ~/Desktop/<UDID>   # a backup folder on this Mac
```

`verify` opens the image on Drive through a **read-only stream**. It needs no room for a copy of the
image, only a read cache of at most `ISTASH_STREAM_LIMIT` (32G), and it can't change anything on Drive.
`--depth` chooses how much is checked; each level includes the ones above it:

| `--depth` | What is checked | Reads from Drive |
|---|---|---|
| `image` | The encrypted image opens with your passphrase, **`fsck_hfs`** finds no file system errors, the backup is complete (required files, `SnapshotState = finished`) and belongs to the right iPhone | little |
| `index` | Your **iPhone backup password** opens the backup; `Manifest.db` (the index of every file) is sound; every file it lists is there, with the expected size | little |
| `files` | **Every** file can be decrypted (or read) and has the right size; every database passes SQLite's integrity check | about the whole backup |
| `full` (default) | Every band of the image matches the **MD5 checksum** Google Drive recorded at upload | the whole image, once more |

`full` is the default because decrypting doesn't notice damage inside a photo or video that keeps its
size; only the MD5 does. It reads the image about twice, so a big iPhone takes several hours. Set
another default with `ISTASH_VERIFY_DEPTH`.

The quick checks run first, so a broken image or a wrong password shows within minutes. If the
contents fail, the MD5 check is skipped, and the output says so.

**Password.** For encrypted backups, `verify` asks for the iPhone backup password (not with `--depth
image`, which doesn't need it). This proves that the password you have opens the backup, which you'll need
for any restore. Press Enter to skip: the files then can't be checked, and the result says
"passed, but NOT decrypted: no backup password given". You can also set `BACKUP_PASSWORD`. The password
never appears on a command line.

**Report.** Each run saves a report to `~/Library/Logs/iphone-gdrive-backup/<UDID>-verify-<timestamp>.log`.
The tool exits non-zero if any backup fails or can't be checked, so it can run from a schedule.

**Results:** `OK` = passed, `INFO` = for your information, `WARN` = worth a look but not
necessarily a problem (e.g. an app database that was already damaged on the iPhone),
`FAIL` = the backup is damaged or can't be opened.

**If the check itself can't go on** (the disk is full, rclone stopped, Drive can't be reached, or another Mac
changed the backup meanwhile), it stops
with an error that says so. That isn't a verdict on the backup: run `verify` again.

With `ISTASH_MODE=download`, `verify` downloads the whole image first and runs the same checks on the
copy; rclone checks each band's MD5 during the download, at every depth.

### Files that differ from the manifest

If files are missing, have another size than the manifest says, or can't be decrypted, the report also has
**totals by group**: what differs, the kind of domain, the extension, whether the file is larger or smaller
than expected, and whether the encryption padding is valid. File names never appear on screen or in the
report.

The names, sizes and times are in a second file, `<report>.details.tsv`. Only you can read it, because **it
names your personal files: don't share it**.

Size differences have been seen in a Finder backup believed to be fine. Why isn't known yet; these groups are
there to find out. Until then, treat such a `FAIL` as "look closer", not as proof of damage
([spec](design/streamed-verify-spec.md#5-the-false-failures-evidence-first-then-rules)).

### Checking a backup folder on this Mac: `--local`

```
iphonestash verify --local ~/Library/Application\ Support/MobileSync/Backup/<UDID>
```

This runs the same content check on any backup folder, for example a Finder backup before you
`import` it. There is no image, so the deepest check is `files`. It needs Full Disk Access for the
MobileSync folder. `import` itself also runs the quick check before copying.

### What verification can't prove

- **Damage inside ordinary files** (photos, videos) that keeps their size is only detected by
  the MD5 check (`--depth full`). MD5 catches damage on Drive or in transit, but not data the iPhone
  sent wrong in the first place.
- **The checker reads Apple's backup format itself**, based on public documentation of the
  format. So far decryption is tested on synthetic backups only; see [Testing](development.md). Run `verify` on
  your first real backup.
- **Only a real restore proves a backup completely.** Restoring to a spare iPhone now and then
  is the ultimate test.
