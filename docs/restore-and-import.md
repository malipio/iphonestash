# Importing, restoring and Finder compatibility

## Moving an existing Finder backup to the remote

If you already have a Finder backup, import it instead of starting from scratch. The next
`backup` then continues from it incrementally instead of making a new full backup.

1. **Make sure the Finder backup is complete and recent.** Let a Finder backup finish without
   errors. The tool refuses a backup that is still in progress (one with a `Snapshot` folder).
2. **Give your terminal access to the backup**, either:
   - **Full Disk Access** (System Settings → Privacy & Security → Full Disk Access → your terminal app, then restart it), then use the path directly:
     ```
     iphonestash import ~/Library/Application\ Support/MobileSync/Backup/<UDID>
     ```
   - **or** copy the backup out with Finder (Finder → iPhone → *Manage Backups…* → right-click → *Show in Finder* → copy the folder, e.g. to `~/Desktop`), then:
     ```
     iphonestash import ~/Desktop/<UDID>
     ```
     This needs disk space for the copy. The UDID is read from the backup's `Info.plist`, so the folder may be renamed.
3. **Run a normal backup** with the iPhone connected:
   ```
   iphonestash backup
   ```
   The log should say `Incremental backup mode.`
4. **Delete the Finder backup** once you're happy (ideally after a test restore): Finder → *Manage Backups…* → *Delete*.

What `import` does:
- checks that the folder is a complete backup and reads the UDID, name and model from `Info.plist`
- refuses if Drive already has a backup for that UDID, because importing would **replace** it (set `ISTASH_FORCE=1` to replace it anyway)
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
   iphonestash list                 # find the backup
   iphonestash mount alex         # any unique part of its name, or the UDID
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
   iphonestash unmount alex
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
  [Moving an existing Finder backup](#moving-an-existing-finder-backup-to-the-remote)). After that, `idevicebackup2`
  continues from it incrementally. This was tested with a mock Finder backup, not yet with a real one.
- **Finder and the tool don't conflict.** They keep separate copies, and you can use both.
