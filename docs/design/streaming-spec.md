# Streamed backups (`ISTASH_MODE=stream`)

**Status:** implemented (2026-12-20) · **Component:** `ips/stream.py`, `workflow.backup_device` · **Depends on:** rclone ≥ 1.65 (`nfsmount`), macOS `hdiutil`

## 1. Problem
Every backup used to download the whole image first (big iPhone: 117 GB, about 1.5 h) and needed that much
free disk. An interrupted download started again from nothing. Most runs are incremental and change only
a few GB.

## 2. Goals
- G1. A usual incremental run reads from Drive only what the backup touches, not the whole image.
- G2. Little local disk: the bands the run changes, plus a small read cache. Soft limit 32 GB.
- G3. Rules unchanged: Drive is modified only by the final upload, from a cleanly detached image that
  passed its checks; any failure before that leaves Drive unchanged and deletes the local data.
- G4. Running out of disk never leaves anything inconsistent, on Drive or on this Mac.

## 3. How it works
1. List the bundle on Drive (`rclone lsjson -R`: path, size, modtime) and keep the list.
2. `rclone nfsmount <remote>:<dir>/<bundle> <staging>/<UDID>/stream.sparsebundle` with
   `--vfs-cache-mode full`, a private cache (`<staging>/<UDID>/stream-cache`),
   `--vfs-write-back 87600h` (rclone never uploads on its own), `-o locallocks` (without it
   hdiutil fails with "No locks available"), `--vfs-cache-max-size` = the soft limit and
   `--vfs-cache-min-free-space` = the reserve, so bands that were only read are evicted first.
   rclone runs as a child in its own session (Ctrl-C reaches only our process, which stops it).
3. `hdiutil attach` the image from the mount. Reads fetch byte ranges on demand. A write first
   downloads the whole band (unless the band is new), then stays in the cache, marked
   `"Dirty": true` in `stream-cache/vfsMeta/…`.
4. `idevicebackup2`, the quick content check, detach, `fsck_hfs` over the stream. No compact.
5. `umount`: rclone exits **without uploading** (checked in the spike). Then list Drive again: it
   must equal the list from step 1, otherwise the run stops (nothing is uploaded).
6. Move the dirty files from the cache to `<staging>/<UDID>/pending-bands/` (a rename on the same
   disk, so no extra space). AppleDouble `._*` files and `.DS_Store` that macOS creates on the NFS
   mount are skipped. A dirty file that isn't fully in the cache stops the run.
7. Upload: `pending-upload` marker, `<UDID>.incomplete` on Drive, `rclone copy --checksum
   pending-bands → bundle`, remove both markers, delete the local data. An interrupted upload
   is finished by `backup`/`resume`. `--checksum` skips the bands that already arrived.

New iPhones (no image on Drive yet) still get a local image that is uploaded whole.
`ISTASH_MODE=download` keeps the old way (download, back up, compact, upload). Use it now and then to
compact the image, because a streamed run never compacts.

## 4. Disk space
- Before the run: at least the reserve must be free (`ISTASH_STREAM_RESERVE`, default 2G), otherwise
  the run refuses (`ISTASH_FORCE=1` skips this). Under the soft limit (`ISTASH_STREAM_LIMIT`, default 32G)
  free, it warns that a large backup may stop.
- During the run a watcher checks free space every 2 seconds:
  - cache above the soft limit: one warning, the run goes on;
  - free space under the reserve: it stops `idevicebackup2`, and the run fails with "out of disk space".
    The usual failure clean-up then runs: detach, stop rclone without uploading, delete the cache.
    Drive is unchanged.
- If the disk fills between two checks, writes fail and the backup or the checks fail. Same clean-up
  and result: nothing broken is ever uploaded, because the upload only starts after all checks pass.
- After the collection step no more space is needed (rename; the upload only reads).

## 5. Failures and resuming
| Failure | Drive | This Mac | Next run |
|---|---|---|---|
| Before the upload (iPhone, check, fsck, out of disk, Ctrl-C) | unchanged | cache and mount removed | starts again from the Drive copy; only the backup itself is repeated, no 117 GB download |
| Drive listing differs after the run | whatever changed it | removed, nothing uploaded | `verify`; investigate (another Mac? rclone?) |
| During the upload | `.incomplete` marker, some bands new | `pending-bands` + `pending-upload` kept | `backup`/`resume` uploads the rest first |
| Hard crash (power, kill -9) before the upload | unchanged | lock, maybe a running rclone and its cache | the next run takes the stale lock, stops the old rclone (pid in `stream.pid`), deletes the cache, starts again |

A failed backup can't continue where it stopped: the half-written image is never uploaded, and the
local changes are discarded. With streaming that costs only the repeated backup, not a download.

## 6. Safety notes
- A deleted or renamed file on the NFS mount would reach Drive immediately (rclone doesn't cache
  them). HFS on a sparse bundle doesn't delete bands outside `compact`, which a streamed run never
  does. The listing check (step 5) catches it anyway.
- The cache is always deleted before a mount, so rclone never finds old dirty files to upload.

## 7. Spike results (2026-12-20)
| Backup | Image | Read from Drive | Changed bands | Peak cache | Time to upload-ready |
|---|---|---|---|---|---|
| old iPhone 5, USB | 1 GB | 0.67 GB | 7 (0.32 GB) | 0.7 GB | 3 min |
| big iPhone, Wi-Fi | 117 GB | 0.57 GB | 145 (9.7 GB, 136 of them new bands) | 10.0 GB | 21.5 min (backup 20.5) |

Drive was unchanged after both. For the big iPhone, the old way would have downloaded 117 GB (about 1.5 h) first.

First real run of the implementation (2026-12-20, the old iPhone 5, USB, with upload): backup 2 min, fsck
over the stream 25 s, 7 changed bands (303 MB) uploaded in 57 s, about 4 min in all. `verify` afterwards
(full download, MD5, fsck, content check without the backup password): passed.

Big iPhone, real run over **USB** with upload (2026-12-20 18:49–19:23, 33.8 min in all). It carried exactly the
changes of the discarded Wi-Fi spike (854 files, 145 bands, 9.0 GiB), so the two compare directly:

| Step | Wi-Fi (spike) | USB (real run) |
|---|---|---|
| Attach over the stream | 24 s | 26 s |
| `idevicebackup2` (incl. passcode entry) | 20 min 32 s | **7 min 27 s** (2.8× faster) |
| `fsck_hfs` over the stream | 23 s | 30 s |
| Upload of 145 bands, 9.0 GiB | n/a | 25 min 16 s (6.1 MiB/s) |

Over USB the upload is now ¾ of the run. Next lever: upload speed (rclone transfers, own Google client ID).

## 8. Later
- Streamed read-only `verify`: implemented 2027-01-02, [streamed-verify-spec.md](streamed-verify-spec.md).
- `mount` streamed read-only, plus a `restore` command: specs [streamed-mount-spec.md](streamed-mount-spec.md) and
  [restore-spec.md](restore-spec.md).
- Snapshots, `compact`, statistics and streaming the first backup: [snapshots-spec.md](snapshots-spec.md),
  [compact-spec.md](compact-spec.md).
- The band list (multi-remote §7) as a cheaper check than the listing.
- Multi-remote: streaming from SMB/NFS shares can attach the image straight from the share.
