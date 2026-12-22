# Streamed `mount`

**Status:** spec (2026-12-20) · **Component:** `ips/stream.py`, `cli.cmd_mount` / `cmd_unmount` ·
**Depends on:** [streamed-verify-spec.md](streamed-verify-spec.md) (read-only `Stream`) ·
**Used by:** [restore-spec.md](restore-spec.md)

## 1. Problem
`mount` downloads the whole image (big iPhone: ~117 GB, about 1.5 h) before you can browse a backup or
restore from it, and needs that much disk.

## 2. Goals
- G1. `mount NAME` is ready in about a minute, whatever the backup's size, with little disk.
- G2. Nothing done on the mount can reach Drive.
- G3. The mount looks writable (Finder, Spotlight, a restore may write), but every change is thrown
  away at `unmount`.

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

## 8. Tests
- Integration: streamed `mount` → files readable, a write lands in the shadow and Drive is
  unchanged → `unmount` leaves nothing; `backup` and `verify` refuse while mounted; a killed rclone
  is cleared by the next command; `ISTASH_MODE=download` mount unchanged.
