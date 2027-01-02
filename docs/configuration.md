# Configuration and backup names

## Configuration

Settings come from, highest priority first:
1. **Environment variables**, e.g. `ISTASH_KEEP_LOCAL=1 iphonestash backup`
2. **The config file** `~/.config/iphone-gdrive-backup/config` (or the file named by `ISTASH_CONFIG`)
3. The defaults below

The config file, staging folder, logs and the Keychain item (`iphone-gdrive-backup` / `image-passphrase`)
use the name `iphone-gdrive-backup`, so backups made with earlier versions keep working.

`init` writes `ISTASH_REMOTE` to the config file. You can add any other `ISTASH_*` setting there, one per line:

```
# ~/.config/iphone-gdrive-backup/config
ISTASH_REMOTE=mydrive
ISTASH_STAGING=/Volumes/External/iphone-staging   # comments are allowed
ISTASH_VERIFY_DEPTH="files"
```

`ISTASH_PASSPHRASE` is never read from the file. The image passphrase belongs in the Keychain.

| Variable | Default | Meaning |
|---|---|---|
| `ISTASH_CONFIG` | `~/.config/iphone-gdrive-backup/config` | Config file location (environment only). |
| `ISTASH_REMOTE` | `gdrive` | rclone remote name. Set by `init`. |
| `ISTASH_REMOTE_DIR` | `iPhoneBackups` | Folder on Google Drive. |
| `ISTASH_STAGING` | `~/Library/Caches/iphone-gdrive-backup` | Where the temporary local image is kept during a run. Point it at an external disk if the internal one is short on space. |
| `ISTASH_LOG_DIR` | `~/Library/Logs/iphone-gdrive-backup` | Backup logs, and the run statistics (`stats.jsonl`). |
| `ISTASH_MODE` | `stream` | `stream` = attach the image streamed from Drive and upload only the changed bands. `download` = download the whole image first (needs its full size on disk; compacts it). |
| `ISTASH_STREAM_LIMIT` | `32G` | Streamed runs: soft limit for local disk use. Above it a backup warns once and goes on. Also caps rclone's cache of bands that were only read. |
| `ISTASH_STREAM_RESERVE` | `2G` | Streamed runs: free space that is never used. A backup or `verify` refuses to start with less, and stops cleanly (nothing uploaded, Drive unchanged) if free space falls under it. |
| `ISTASH_KEEP_LOCAL` | `0` | `1` = keep the local image after upload. The next run then skips most of the download (it is a fast `rclone sync`), at the cost of disk space. |
| `ISTASH_COMPACT` | `1` | `1` = compact the image before upload (downloaded images only; skipped on battery power, where `hdiutil` refuses to compact). |
| `ISTASH_FORCE` | `0` | `1` = ignore the free-space check and (for `backup`) the "incomplete upload" marker. |
| `ISTASH_IMAGE_SIZE` | `1t` | Maximum size of a **new** image. It is sparse, so it only uses what is written. |
| `ISTASH_BAND_MB` | `64` | Band size of a **new** image. Bigger means fewer files on Drive but larger uploads per change. |
| `ISTASH_CHECK` | `1` | `1` = check every new backup (completeness + file system) before uploading it. |
| `ISTASH_VERIFY_DEPTH` | `full` | How much `verify` checks: `image`, `index`, `files` or `full` (see [Verifying backups](verifying.md)). It replaces `ISTASH_VERIFY_SAMPLE`, which is ignored. |
| `ISTASH_PROGRESS_SECS` | `10` (`60` when not a terminal) | Seconds between progress lines. |
| `BACKUP_PASSWORD` | (asked) | iPhone backup password for `verify` of encrypted backups. Also used by `idevicebackup2`. |
| `ISTASH_PASSPHRASE` | (Keychain) | Image passphrase. Intended for testing; normally use the Keychain. |
| `RCLONE_*` | | Any rclone flag, e.g. `RCLONE_BWLIMIT=10M`, `RCLONE_TRANSFERS=8`. |

## Backup names on the remote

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
iphonestash verify alex
iphonestash mount "15 pro"
```

If the text matches several backups, the tool lists them and asks you to be more specific.

Your own files on the Mac stay keyed by UDID: the temporary copy in `ISTASH_STAGING` and the logs.
