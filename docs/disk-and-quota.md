# Disk space, quotas and limitations

## Disk space, upload size and quota

- **Local disk during a streamed run (the default):** the bands the backup changes, plus a small
  cache of what it read. A 117 GB image with 9.7 GB of changes needed 10 GB. Soft limit
  `ISTASH_STREAM_LIMIT` (32G): above it you get a warning. If free space falls under
  `ISTASH_STREAM_RESERVE` (2G), the run stops cleanly: nothing is uploaded, Drive is unchanged, the
  local data is deleted, and the next run starts again normally.
- **Local disk during `verify`:** a read cache of at most `ISTASH_STREAM_LIMIT` (32G); no copy of the image. It
  stops if free space falls under `ISTASH_STREAM_RESERVE`. `verify` downloads a lot, though: up to twice
  the image ([depths](verifying.md#on-demand-verify)).
- **Local disk with `ISTASH_MODE=download` and for the first backup:** about the size of the
  iPhone's backup, which is roughly the phone's *used* storage minus iCloud-only data and apps.
  The tool estimates it from the phone and refuses to start if there isn't enough free space. Use
  `ISTASH_STAGING=/Volumes/<external>/…` to use an external disk instead.
- **Local disk between runs:** nothing (unless `ISTASH_KEEP_LOCAL=1`).
- **First upload:** the full backup.
- **Later uploads:** only the 64 MB bands that changed. A small change still uploads at least one
  whole band; new photos and videos, message databases and `Manifest.db` make up most of a
  typical incremental upload.
- **Download on every run:** streamed, only what the backup reads plus the bands it changes
  (0.6 GB for a 117 GB image). With `ISTASH_MODE=download`, the whole image.
- **Drive quota:** the image size, plus Drive's 30-day revisions and trash for replaced bands.
- **Google limits:** ~750 GB upload per day per account (the tool stops cleanly and resumes
  later), and ~2 new files per second (not a problem with 64 MB bands).

## Limitations and caveats

- **Not tested end to end against real Google Drive and a real iPhone backup yet.** See [Testing](development.md).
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
  `ISTASH_MODE=download` now and then (it compacts; turn that off with `ISTASH_COMPACT=0` if it ever
  causes problems).
- **No automatic schedule yet.** Run it yourself, or add a `launchd` job (e.g. nightly, or when
  the iPhone is connected).
- **Not visible in Finder.** Showing Drive backups in Finder's *Manage Backups* / *Restore Backup*
  (streamed, read-only) is specified in [the Finder bridge spec](design/finder-bridge-spec.md),
  but not built yet.
- **Backups are one rolling copy per iPhone,** not a series of dated snapshots. Older versions
  exist only through Drive's 30-day revision history.
