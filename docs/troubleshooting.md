# Troubleshooting

| Symptom | Fix |
|---|---|
| `rclone remote '…:' not found` | Run `iphonestash init --remote <name>`. `rclone listremotes` shows the names. |
| `image passphrase not found in the Keychain` | Run `iphonestash init`. |
| `cannot talk to <UDID> — unlock the iPhone and tap 'Trust'` | Unlock the phone, accept the *Trust* prompt, or run `idevicepair -u <UDID> pair`. |
| `not enough free space` | Free space, or set `ISTASH_STAGING` to an external disk. |
| `the Drive copy is marked incomplete` | Run `resume` on the Mac that was uploading; otherwise `ISTASH_FORCE=1`. |
| `'…' matches several backups` | Use a longer part of the name, or the UDID (`list` shows both). |
| `Google Drive has 2 backup folders for <UDID>` | Two folders on Drive belong to the same iPhone (e.g. one copied by hand). Keep the right one and delete the other. |
| `<UDID> is busy` | Another run is in progress for that iPhone. Wait for it to finish. |
| `image is mounted by 'mount'` | Run `iphonestash unmount <UDID>` first. |
| `import`: `cannot read …/Info.plist` | Give your terminal Full Disk Access, or copy the backup out with Finder first. |
| `import`: `Google Drive already has a backup` | Importing would replace it. Use `ISTASH_FORCE=1` only if that's what you want. |
| `the new backup failed its check — NOT uploaded` | See the log. Usually the backup was interrupted; run `backup` again. |
| `file system check FAILED` (`verify`) | The image on Drive is damaged. Make a new backup as soon as possible: `backup` downloads the image, so delete the damaged one on Drive first (`rclone purge "<remote>:iPhoneBackups/<name> (<model>) [<UDID>].sparsebundle"`; `list` shows the name), then run `backup`. |
| `verification FAILED`, files with the wrong size | Not necessarily damage: see [Files that differ from the manifest](verifying.md#files-that-differ-from-the-manifest). |
| `verify`: `FAIL  bands/…: differs from the MD5` | That part of the image on Drive is damaged. Make a new backup as for a failed file system check (above). |
| `verify`: `the connection to Drive was lost` or `out of disk space` | The check stopped; it says nothing about the backup. Run `verify` again. |
| `the remote … stores no MD5 checksums` | Use `verify --depth files`. |
| `wrong backup password` | This is the **iPhone** backup password (set in Finder), not the image passphrase. |
| `compacting the image failed` | Retry with `ISTASH_COMPACT=0`. |
| `not compacting: the Mac is on battery power` | Not an error: `hdiutil` only compacts on AC power. The backup is uploaded uncompacted; run `ISTASH_MODE=download` on AC power to reclaim the space. |
| Backup failed | Read the log in `~/Library/Logs/iphone-gdrive-backup/`. Common causes: phone locked, cable disconnected, phone asked for its passcode and nobody entered it. |
| Slow uploads / `rateLimitExceeded` | Create your own Google client ID for rclone (see [Setup](usage.md#setup)); limit bandwidth with `RCLONE_BWLIMIT`. |
