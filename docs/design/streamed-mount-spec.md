# Streamed `mount`, `unmount` and `download`

**Status:** spec (2026-12-20, extended 2026-12-30), needs a spike (M1–M2) · **Component:** `ips/stream.py`,
`cli.cmd_mount` / `cmd_unmount` / `cmd_download` ·
**Depends on:** [streamed-verify-spec.md](streamed-verify-spec.md) (read-only `Stream`) ·
**Used by:** [restore-spec.md](restore-spec.md)

## 1. Problem
`mount` downloads the whole image (big iPhone: ~117 GB, about 1.5 h) before you can browse a backup or
restore from it, and needs that much disk. There is no way to see what is mounted, to unmount everything, or to
copy a backup out to a folder.

## 2. Goals
- G1. `mount NAME` is ready in about a minute, whatever the backup's size, with little disk.
- G2. Nothing done on the mount can reach Drive.
- G3. The mount looks writable (Finder, Spotlight, a restore may write), but every change is thrown
  away at `unmount`.
- G4. `mount` without arguments shows what is mounted; `unmount -a` unmounts everything.
- G5. `download NAME --to FOLDER` copies a backup out as a plain folder, without needing room for the image too.

## 3. How it works (`ISTASH_MODE=stream`, the default)
1. Same refusals as today (lock, pending upload). Already mounted: print where, exit 0.
2. Read-only `Stream` (as in verify) and `hdiutil attach -readonly -shadow <stage>/mount.shadow` at
   the usual mount point. The shadow file takes any writes; it's deleted at `unmount`. The message
   "Changes made here are never uploaded" stays true.
3. Unlike verify, rclone **outlives the command**: it runs in its own session, its pid goes to
   `stream.pid`, and a new marker `<stage>/stream.kept` says the mount is deliberate.
4. `unmount NAME`: detach, stop rclone, delete cache, shadow and markers (`remove_tree`).

The `mount` message keeps the manual `idevicebackup2` and Finder instructions, and points to
`restore` once that exists.

`ISTASH_MODE=download` keeps today's mount (full download, read-write local image).

### 3a. Listing and unmounting
- **`mount`** without arguments lists the mounted backups: name, path, streamed or downloaded, since when. It uses only
  local state (staging and the mount table), so it works without Drive; then the folder name comes from the stage's
  `remote-name` file, which a streamed mount must write too. Nothing mounted: says so, exit 0.
- **`unmount NAME`** exists today and stays.
- **`unmount -a`** (`--all`) unmounts every backup that `mount` lists. A failure doesn't stop the others, and the exit code
  is then non-zero. A mount owned by a running command (its lock is held) is skipped and named, never torn down.

### 3b. `download NAME --to FOLDER`
Writes the plain `<UDID>` backup folder, in Finder's layout, to `FOLDER/<UDID>`. The image's encryption is gone from
the copy; the iPhone's own backup encryption stays. The output says so, and warns when the backup isn't encrypted by
the iPhone, because the copy is then readable by anyone.
1. Refuse if `FOLDER` doesn't exist, `FOLDER/<UDID>` exists, there is too little space (size of the backup + the reserve),
   or `FOLDER` is inside `~/Library/Application Support/MobileSync` after resolving links: the tool never touches it.
2. Read-only stream and mount owned by this run, as in `verify`.
3. `rclone copy` into `FOLDER/<UDID>.partial`: it compares checksums of every file it copies and shows progress.
4. The content check at depth `image`, then rename to `<UDID>`.

A failure or Ctrl-C keeps `<UDID>.partial`; running the command again continues it. Nothing else is left behind.

## 4. Locks and stale clean-up
`Job.take_lock()` calls `stop_stale()` today, which would tear down a deliberate mount. With
`stream.kept` present and rclone alive, `stop_stale()` leaves it alone and the commands that need
the device (`backup`, `verify`, `resume`, `import`) refuse with "mounted — run: unmount NAME", as
they do for a download mount today. With rclone dead (reboot, crash), the mount is stale and is
cleared as now. `list` shows "mounted (streamed)".

## 5. Disk space
The cache is capped at `ISTASH_STREAM_LIMIT` and kept above `ISTASH_STREAM_RESERVE`
(`--vfs-cache-min-free-space`); data that was only read is evicted as needed. The shadow file grows
only with writes. No `DiskGuard`: no process of ours runs while the mount sits there, so rclone's
own limits do the job.

## 6. To find out (spike)
| # | Question | How | If not |
|---|---|---|---|
| M1 | Does `hdiutil attach -shadow` work on an image read through a read-only `nfsmount`? | old iPhone 5 | plain `-readonly`; writes then fail, and `restore` depends on its R1 |
| M2 | A mount left up for hours: does it survive Mac sleep and network changes? | leave it up overnight | document "unmount before sleep"; `unmount` then remount |

## 7. Code
- `stream.py`: `Stream(readonly=True, kept=False)`; `stop_stale()` respects a live `stream.kept`;
  `is_kept(s, udid)`.
- `image.attach(..., shadow=path)`.
- `cli.py`: `cmd_mount` / `cmd_unmount` streamed branches; `list` status; help text.

- `cli.py`: `mount` without arguments, `unmount -a`, `download --to`. `workflow.download_one`.

## 8. Tests
- `mount` lists none, one and two mounts, also with Drive unreachable; `unmount -a` with one failing still unmounts the
  other and exits non-zero, and skips a mount owned by a running command.
- `download`: the copy equals the source; each refusal of §3b; Ctrl-C, then a second run completes it.
- Integration: streamed `mount` → files readable, a write lands in the shadow and Drive is
  unchanged → `unmount` leaves nothing; `backup` and `verify` refuse while mounted; a killed rclone
  is cleared by the next command; `ISTASH_MODE=download` mount unchanged.
