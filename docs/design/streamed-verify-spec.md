# Streamed `verify`

**Status:** spec (2026-12-20) · **Component:** `ips/stream.py`, `workflow.verify_one`, `cli.cmd_verify` ·
**Depends on:** [streaming-spec.md](streaming-spec.md) (implemented)

## 1. Problem
`verify` downloads the whole image first. On 2026-12-20 `verify` of the big iPhone refused to start: it needed
up to ~139.9 GB and only 129.4 GB was free. Backups no longer need that much disk (streaming),
so verifying them shouldn't either. Milestone 1 can't finish until the big iPhone is verified.

## 2. Goals
- G1. `verify` proves what it proves today: every band on Drive matches the MD5 Drive recorded at
  upload, the file system is sound, the backup opens with the backup password and its files are
  readable.
- G2. Disk: no copy of the image. At most a read cache capped at `ISTASH_STREAM_LIMIT` (32G), and the
  run stops if free space falls under `ISTASH_STREAM_RESERVE` (2G).
- G3. Read-only: nothing a verify does can reach Drive, whatever fails.
- G4. A quick verify in minutes for everyday use; the full MD5 pass when wanted.

## 3. How it works (`ISTASH_MODE=stream`, the default)
Same refusals as today first: the per-device lock (which also clears stale stream mounts), an image
mounted by `mount`, a pending upload here, a `<UDID>.incomplete` marker on Drive.

1. **[1/4] image**: `rclone nfsmount --read-only` of the bundle to
   `<staging>/<UDID>/stream.sparsebundle`, with `--vfs-cache-mode full`, the private cache
   `<staging>/<UDID>/stream-cache` (deleted before and after), `--vfs-cache-max-size` = soft
   limit, `--vfs-cache-min-free-space` = reserve, `-o locallocks`. No write-back flags are needed:
   a read-only mount can't write. `hdiutil attach -readonly -nomount`, then `fsck_hfs -fn`.
2. **[2/4] mount read-only**: `hdiutil attach -readonly` at the usual mount point.
3. **[3/4] backup contents**: today's checker, unchanged (backup password, keybag, `Manifest.db`,
   size of every file, sample read/decryption). `--sample all` streams the whole backup through
   the capped cache. Then detach and stop rclone.
4. **[4/4] bands**: `rclone md5sum <bundle>` (MD5s Drive stored, no download) and
   `rclone md5sum --download <bundle>` (reads every band from Drive and hashes it in memory, no
   disk). The two lists must be equal: a band missing from either, or with a different MD5, is a
   FAIL that names the band. Progress every `ISTASH_PROGRESS_SECS`: bands done/total, GB, speed, ETA
   (rclone prints one line per finished band, counted against the listing).

The order differs from today (MD5 was first, as part of the download): the minutes-long checks run
first, so a broken image or a wrong password fails fast; the long MD5 pass (big iPhone: ~117 GB read,
about 1.5 h) comes last.

`--no-md5` (or `ISTASH_VERIFY_MD5=0`) skips step 4. The output and the report then say
"bands NOT checked against Drive's MD5" instead of "verification passed" alone, and the exit code
is still 0. `ISTASH_MODE=download` keeps today's verify unchanged.

## 4. What it proves, compared with today
| Check | Download verify | Streamed verify |
|---|---|---|
| Bands match Drive's MD5 | yes, during the download | yes, step 4 (skipped with `--no-md5`) |
| File system (`fsck_hfs`) | yes | yes, over the stream |
| Backup password, Manifest.db, sizes, samples | yes | yes, unchanged checker |
| Missing bands | not detectable without the band list | same (band list: multi-remote §7) |
| Disk needed | the whole image (big iPhone ~120 GB) | cache ≤ 32G (usually < 1 GB), plus the 2G reserve |

## 5. Disk space
- Before: the reserve must be free (`ISTASH_FORCE=1` skips the check); under the soft limit, a warning.
- During steps 1–3 the `DiskGuard` watcher runs; free space under the reserve stops the checker or
  fsck and the run fails with "out of disk space". Drive is untouched (read-only), the cache is
  deleted.
- Step 4 writes nothing to disk.

## 6. Failures
| Failure | Drive | This Mac | Next run |
|---|---|---|---|
| Any check fails, out of disk, Ctrl-C | unchanged (read-only) | detached, rclone stopped, cache deleted | runs from the start |
| Drive unreachable / rclone dies | unchanged | same clean-up | fatal error, never "no backup" |
| Hard crash (power, kill -9) | unchanged | lock, maybe rclone and its cache | the next command's lock clears the stale mount and cache |

A failed verify never changes anything, so there is nothing to resume: run it again.

## 7. Safety
- Read-only twice: rclone `--read-only` (writes and deletes fail with EROFS) and `hdiutil -readonly`.
- Staging is deleted only with `paths.remove_tree()`, which refuses while anything is mounted inside.
- `Job.__exit__` stops the stream on every exit path (as for backups); `stop_stale()` covers crashes.

## 8. Code
- `stream.py`: `Stream(..., readonly=True)` (adds `--read-only`, drops the write-back flags);
  `md5_check(s, folder, progress)` → list of problems.
- `workflow.verify_one`: a streamed branch next to the download one; attach/check/report shared.
- `config.py`: `ISTASH_VERIFY_MD5` (default `1`). `cli.py`: `verify --no-md5`, help text.

## 9. Tests
- Integration (the local remote stands in for Drive): streamed verify passes and leaves nothing
  behind; wrong backup password fails; a damaged band fails (caught by fsck or the checker, because
  a local remote computes MD5 on the fly, so step 4 alone can't see it there); `--no-md5` skips step
  4 and says so; Ctrl-C during step 3 leaves nothing mounted or running and Drive unchanged;
  `ISTASH_MODE=download` verify unchanged; verify refuses while a streamed `mount` is up.
- Unit: comparing the two MD5 lists (missing, extra, different band).

## 10. Then
- Real run: `verify` of the big iPhone with the backup password (the user runs it). Closes milestone 1.
- `docs/verifying.md`; streaming spec §8; master plan.
