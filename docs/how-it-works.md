# How iphonestash works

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

```mermaid
flowchart TB
    drive[("Google Drive<br/>iPhoneBackups/iPhone Alex (iPhone 15 Pro) [UDID].sparsebundle")]
    phone(["iPhone<br/>USB or Wi-Fi"])
    subgraph mac ["Mac"]
        attach["1. Attach<br/>stream: rclone nfsmount, changes kept in a local cache<br/>download: copy the whole image to the staging folder"]
        backup["2. Backup<br/>idevicebackup2 into the mounted image, quick check"]
        detach["3. Detach<br/>unmount, fsck_hfs, collect the changed bands"]
        delete["Delete the local copy"]
    end
    drive -->|"read on demand, or download"| attach
    attach --> backup
    phone --> backup
    backup --> detach
    detach -->|"upload changed bands only"| drive
    detach --> delete
```

For each connected iPhone:

1. **Attach**
   - **Stream** the phone's image from Drive (the default, `ISTASH_MODE=stream`): rclone mounts the
     image's folder (`rclone nfsmount`), reads fetch only what is needed, and every change stays
     in a private local cache. rclone never uploads on its own. See
     [the streaming spec](design/streaming-spec.md).
   - Or, with `ISTASH_MODE=download`, download the whole image first (the old way).
   - On the first run, create a new encrypted image locally instead.
   - If the phone has been renamed, rename its folder on Drive first (see [Backup names](configuration.md#backup-names-on-the-remote)).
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

## Statistics and file history

To find out what makes uploads large, each successful run records two things. If either can't be written, the log
says so and the backup goes on.

- **Totals**, one line per run in `~/Library/Logs/iphone-gdrive-backup/stats.jsonl` on this Mac, written just before the upload:
  start time, version, UDID, kind of run (`stream`, `download`, `first`, `import`), duration up to the upload, files and bytes
  received, numbers of the new and rewritten bands, band size, bytes to upload, image size and the space used inside it.
  `gaps_reserved` is always 0 for now. The file holds no names or IDs of backed-up files. You can delete it at any time.
- **File history**, one small file per `backup` in `.iphonestash/history/` at the top of the encrypted image: which files were new,
  replaced or deleted, with their old and new sizes. Files are identified by their name in the backup, a hash of the app's domain
  and the path. These hashes can be matched to known files, so they are kept only inside the encryption and never logged.
  The backup folder itself isn't touched. An `import` writes no history; it starts with the next `backup`.

For this the backup's files are listed before and after each backup. The log shows how long each listing took.

## What the tool does not do

- It **never touches** `~/Library/Application Support/MobileSync`, so it doesn't need Full Disk Access.
- It never puts the image passphrase on the command line. The passphrase goes to `hdiutil` through stdin.
