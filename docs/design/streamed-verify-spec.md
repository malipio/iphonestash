# Streamed `verify`

**Status:** implemented 2027-01-02 (milestone 1a2), except the PASS/FAIL rules (§5, steps 3–6: milestone 1a3), which wait for
the evidence from real backups · **Component:** `ips/stream.py`, `ips/checker.py`, `ips/evidence.py`, `ips/crypto.py`,
`workflow.verify_one`, `cli.cmd_verify` · **Depends on:** [streaming-spec.md](streaming-spec.md) (implemented)

## 1. Problem
- `verify` downloads the whole image first. On 2026-12-20 `verify` of the big iPhone refused to start: it needed
  up to ~139.9 GB and only 129.4 GB was free. Milestone 1 can't finish until the big iPhone is verified.
- It checks a random sample of 100 files. For a verification that proves little, but checking all of them is slow:
  every file key costs ~24 `openssl` processes.
- It reports problems (wrong file sizes and others) on a Finder backup believed to be clean. The cause is unknown,
  and `check` saved no report. That backup now exists only on Drive.
- `check FOLDER` is a separate command for the same job on a local folder.

## 2. Goals
- G1. `verify` proves that every band on Drive matches the MD5 Drive recorded at upload, the file system is sound,
  the backup opens with the backup password, and **every** file in it can be decrypted. No sampling.
- G2. The user chooses how deep to check (`--depth`), from minutes to hours.
- G3. Disk: no copy of the image, only a read cache capped at `ISTASH_STREAM_LIMIT`; the run stops if free space falls
  under `ISTASH_STREAM_RESERVE`.
- G4. Read-only: nothing a verify does can reach Drive, whatever fails.
- G5. A clean backup passes, by rules the user has confirmed (§5).

## 3. User experience
```
iphonestash verify                            # every backup on Drive, everything
iphonestash verify alex --depth index         # one backup, in minutes
iphonestash verify --local ~/Desktop/<UDID>   # a backup folder on this Mac
```

| `--depth` | Adds to the level above | Reads from Drive |
|---|---|---|
| `image` | the image opens, `fsck_hfs`, required files present, backup finished, right iPhone | little |
| `index` | backup password, `Manifest.db`, every listed file present with its size | little |
| `files` | every file decrypted, every database opened and checked | about the whole backup |
| `full` (default) | MD5 of every band | the whole image, once more |

- `ISTASH_VERIFY_DEPTH` sets the default. `full` is the built-in default because decrypting doesn't notice damage inside
  a photo or video that keeps its size; only the MD5 does. The big iPhone then reads ~125 GB twice: several hours.
- `--sample` is removed (an error that points to `--depth`), and so is `ISTASH_VERIFY_SAMPLE` (a note that it is ignored).
- **`--local FOLDER`** replaces `check FOLDER`. A switch, not a bare path, because a folder in the current directory can
  have the same name as a backup on Drive. No image or bands there, so `full` means `files`. It can't be combined with
  backup names. `check` prints a pointer to it. It saves a report like any other verify.
- Without the backup password, encrypted files can't be checked. The result then says
  "passed, but NOT decrypted: no backup password given".

## 4. How it works
**Streamed (`ISTASH_MODE=stream`, the default).** Same refusals as today first: the per-device lock (which also clears
stale stream mounts), an image mounted by `mount`, a pending upload here, a `<UDID>.incomplete` marker on Drive.
1. **Image**: `rclone nfsmount --read-only` of the bundle, with the same private cache and limits as a backup but no
   write-back flags; `hdiutil attach -readonly -nomount`, then `fsck_hfs -fn`.
2. **Mount** read-only (`hdiutil attach -readonly`).
3. **Contents**: the checker, to the chosen depth. Then detach and stop rclone.
4. **Bands** (`full` only): `rclone md5sum <bundle>` (MD5s Drive stored) against `rclone md5sum --download <bundle>`
   (reads every band, hashed in memory, no disk). A missing or different band is a FAIL that names it. A remote without
   MD5s is an error that suggests `--depth files`; it is asked for first (`rclone backend features`), not
   after hours of checking. Progress: bands, GB, speed, time left.

Quick checks run first, so a broken image or wrong password fails in minutes. If the contents fail, the band pass is
skipped, and the output says so.

**Reading order.** With every file read over the stream, order matters: the manifest's order is random with respect to
the image, and would fetch bands again after the capped cache evicted them. Read files in inode order, which should be
close to the order they were written in. To confirm on a real backup (§9): after the contents, `verify` prints how much it
read from Drive and the size of the image.

**`ISTASH_MODE=download`** keeps today's path, with the same depth levels. The download itself checks each band's MD5; `full` adds
`--checksum`, so that bands of a local copy kept by `ISTASH_KEEP_LOCAL=1` are compared too.

**Crypto.** `ips/crypto.py` calls macOS's CommonCrypto through `ctypes` (key unwrap and AES-CBC) and replaces `openssl`.
No new dependency and **no fallback**. Tried on 2026-12-30: the unwrap matches an RFC 3394 test vector, and decryption
matches files encrypted with `openssl`, from 0 bytes to 3 MB.

## 5. The false failures: evidence first, then rules
Nothing about PASS/FAIL changes until the user has confirmed the algorithm.
1. The checker records every file that differs from the manifest: what differs, domain, extension, size in the
   manifest, on disk and decrypted, whether the padding is valid, times in the manifest and on disk.
2. **Screen and report**: totals by group only (kind of domain, extension, larger/smaller, padding). **Details**: one line
   per file in `<report>.details.tsv`, readable only by the user (0600), because it names personal files.
3. Run it on **the iPhone 6 backup** first: 9.3 GB, imported from Finder on 2026-12-27 with no backup since, so the
   cheapest untouched Finder backup. Then the big iPhone, which `check` was run on. The user runs these and types the password.
4. Hypothesis, **not proven**: files that changed while the iPhone was backing them up, so the manifest's size is stale.
   Valid padding with another size would point to that; invalid padding points to damage.
5. **Decision (user):** what counts as OK, WARN and FAIL for each group. It goes into this section and the master plan.
6. Then the rules change, and each confirmed case is added to `tests/make_backup.py` and the checker tests.

Until step 6 today's rules stay: size on disk differs → WARN; missing, unreadable or wrong decrypted size → FAIL.

## 6. Disk space
- Before: the reserve must be free (`ISTASH_FORCE=1` skips the check).
- Steps 1–3: `DiskGuard` runs; free space under the reserve stops the check with "out of disk space". rclone is told to
  keep twice the reserve free, so it evicts cached bands before the guard steps in.
- Databases are decrypted one at a time to a temporary file and deleted. Running out of space there is reported as
  such, never as a damaged file. Step 4 writes nothing.

## 7. Failures and safety
| Failure | Drive | This Mac | Next run |
|---|---|---|---|
| Any check fails, out of disk, Ctrl-C | unchanged (read-only) | detached, rclone stopped, cache deleted; report kept | runs from the start |
| Drive unreachable / rclone dies | unchanged | same clean-up | fatal error, never "no backup" |
| Hard crash (power, kill -9) | unchanged | lock, maybe rclone and its cache | the next command clears them |

- If rclone dies, macOS blocks everything that reads the NFS mount, without a time limit (found while testing). A watcher
  therefore unmounts a read-only stream by force when rclone ends by itself; the reads then fail.
- A read error says something about the backup only if the connection still works: after an error, and before a failed
  result, the free space, rclone and Drive are checked first (`Stream.check`). If one of them is the cause, the check ends
  with that error instead of a verdict.
- The connection may also be gone only for a while: files and bands that could not be read are read once more at the end
  of their step, and only then count as a FAIL.
- If the bundle's listing on Drive changed during the check (a backup from another Mac), it ends with "not verified":
  a mix of old and new bands looks damaged.
- A local image kept by `ISTASH_KEEP_LOCAL=1` isn't used by a streamed `verify` and survives one that fails.
- Read-only twice: rclone `--read-only` and `hdiutil -readonly` (also for `fsck`, which today attaches read-write).
- Staging is deleted only with `paths.remove_tree()`; `Job.__exit__` stops the stream on every exit path.

## 8. Code
- `stream.py`: `Stream(readonly=True)`, `DiskGuard(readonly=True)`, `md5_check(s, folder)`.
- `checker.py`: `depth` instead of `quick`/`sample`; a callback per file and chunk so the guard can stop it.
- `evidence.py` (new): the evidence of §5. `crypto.py` (new). `image.fsck(readonly=True)`. `workflow.verify_one`, `verify_local`.
- `config.py`: `ISTASH_VERIFY_DEPTH`. `cli.py`: `--depth`, `--local`, `check` pointer, help.
- The run statistics and file history of [compact-spec.md §3](compact-spec.md#3-statistics-and-file-history) ship before this, as milestone 1a1.

## 9. Tests
- Integration: a streamed verify passes and leaves nothing behind; each depth runs exactly its parts; no password is
  reported as such; wrong password fails; a damaged image fails; a band whose stored MD5 differs fails (the local test
  remote computes MD5s on the fly, so the fake `rclone` must report another one); Ctrl-C and low disk clean up;
  `ISTASH_MODE=download`; `--local` when a backup has the same name; file names never on screen; Drive unchanged.
- Unit: RFC 3394 and AES vectors; comparing MD5 lists.
- Real, by the user: iPhone 6, then the big iPhone, with the backup password. Measure time and bytes read from Drive
  against the backup's size (reading order, §4). Closes milestone 1.

## 10. Then
`docs/verifying.md`, `docs/usage.md`, `docs/configuration.md`; streaming spec §8; master plan.
