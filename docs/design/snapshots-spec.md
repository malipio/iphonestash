# Snapshots and `compare`

**Status:** spec (2026-12-30), needs a spike (S1–S6) · **Component:** new `ips/snapshots.py`, `ips/remote.py` (upload),
`ips/stream.py` · **Depends on:** [backup-info-spec.md](backup-info-spec.md), [streamed-mount-spec.md](streamed-mount-spec.md)

## 1. Problem
There is one rolling copy per iPhone. Something deleted on the phone is gone from the backup after the next run, except
in Drive's own 30-day history, which can't put a consistent image back together. And a run doesn't say what it changed.

## 2. Goals
- G1. Every backup stays available as a numbered version. All are kept by default; a maximum can be set per image.
- G2. A version costs only the bands that a later run replaced. Nothing is uploaded twice.
- G3. The current backup stays exactly as today: same folder, readable by older versions of the tool.
- G4. An old version is either exactly what it was, or refused.
- G5. `compare` shows what differs between two versions, and `backup` reports what it changed.

## 3. User experience
```
$ iphonestash snapshots alex                     # illustrative values
  #  BACKUP DATE        CHANGES SINCE THE PREVIOUS ONE              EXTRA SPACE
 12  2026-12-20 18:49   ?                                           0.6 GB
 13  2027-01-03 20:10   +310 new, 95 changed, 12 removed, 2.1 GB    current

$ iphonestash snapshots alex --max 10            # for this iPhone only
$ iphonestash mount alex --snapshot 12
$ iphonestash compare alex                       # newest snapshot against the current backup
$ iphonestash compare alex 9 12
$ iphonestash delete alex --snapshot 12
```

**Numbers.** Every backup gets a number that counts up per iPhone, the current one included, and keeps it when a newer one
replaces it. Existing backups start at 1. Numbers aren't reused after a deletion. `--snapshot 2026-12-20` works too if exactly
one version has that date (local time).

**`--snapshot`** is accepted by `mount`, `verify`, `download`, `restore` and `delete`. `backup` always continues from the
current version.

**Maximum.** `snapshots NAME --max N` stores it in `info.json`; `ISTASH_MAX_SNAPSHOTS` applies to images without their own.
It counts old versions, not the current backup.

| Value | Meaning |
|---|---|
| `-1` (default) | keep all |
| `0` | snapshots off: replaced bands aren't kept, as before this spec |
| `N` ≥ 1 | keep the newest N |

Anything else is an error. Lowering the maximum doesn't delete anything at once: the command says what the next backup will
prune. That includes `0`: the next successful backup deletes the snapshots that exist. `compare` then has nothing to compare
with, but `backup` still reports its changes. If `info.json` is lost, the image's own maximum is lost with it and the setting applies.

## 4. Storage: replaced bands, kept
```
iPhoneBackups/
  iPhone Alex (iPhone 15 Pro) [UDID].sparsebundle/     current version, as today
  UDID.snapshots/
    0012-20261220T174935Z/
      listing.json        every file of version 12: path, size, MD5
      files/bands/…       the bands of version 12 that version 13 replaced
```
The upload gets three more steps (**bold**):
1. `pending-upload` and `.incomplete` markers.
2. **Upload `listing.json`** of the version being replaced, from the listing the run already takes (plus MD5s).
3. `rclone copy --checksum` of the changed bands, **with `--backup-dir <snapshot>/files`**: rclone moves each band it is about
   to replace there, on the server. In download mode the same option on `rclone sync` also keeps bands that `compact` drops.
4. Remove the markers, write `info.json`, **prune** if the maximum isn't `-1`.

With maximum `0` step 2 and `--backup-dir` are skipped.

- The snapshot's name (number and backup time) is saved in the stage before step 1, so `resume` uses the same folder.
- `import` with `ISTASH_FORCE=1` replaces the whole image. The old one becomes a snapshot the size of a full copy.
- A folder on Drive carries the number. If `info.json` is lost, the current number is the highest folder + 1. Only if the
  newest snapshot was deleted as well, or snapshots are off, could a number be used twice.

**Cost:** the bands a run rewrites. In the real runs so far 0.3–0.9 GB, but nearly all of those were the first run on a fresh image. In a
synthetic series, later runs with ~220 MB of new data rewrote or added **3.9 GB** each, as new files were scattered over old gaps; with the
gaps reserved and 16 MB bands it was **0.38 GB** ([compact-spec.md §2](compact-spec.md#2-fewer-changed-bands-per-run)). For daily backups
that is up to ~1.4 TB or ~140 GB a year, so that part should ship **before** snapshots. Uploads don't grow; Drive quota does.
(Today's replaced bands count too, but only for 30 days.)

## 5. Reading an old version
Version 12 = its own `files/`, then those of 13, 14, …, then the current bundle; for each path the first one wins.
1. Read-only rclone `union` of those folders in that order, excluding every path that isn't in version 12's `listing.json`
   (bands that were added later).
2. List the result: paths, sizes and MD5s must equal `listing.json` **exactly**, or refuse and name what differs.
3. From there as for any read-only stream.

`verify --snapshot N --depth full` compares the bands it reads with `listing.json`. The rclone remote is defined through
environment variables of that one process, so names with spaces and brackets need no quoting and the user's rclone
config isn't touched.

## 6. Deleting and pruning
- **Oldest:** purge its folder. No other version needs it.
- **Middle:** older versions may need its bands. First move each one into the next older snapshot, if that version's listing has
  the path and its `files/` doesn't; then purge the rest. Until the purge both places are read, so an interruption is harmless
  and a second run finishes.
- **The current version** can't be deleted with `--snapshot`, only with the whole backup.
- Pruning runs only after a successful upload, oldest first, and never touches the snapshot just made. A failure is a warning.
- Both take the device lock and refuse while anything of that iPhone is mounted.

## 7. `compare` and the report of `backup`
**`compare NAME [N1 [N2]]`**: no number = newest snapshot against current; one = that one against current. It extracts the index
of one version, detaches it, then the other, so there is one stream at a time.
- **With the backup password:** new, changed and removed files, by app/domain with counts and sizes; `--files` lists them.
- **Without:** totals only, from the names (hashes), sizes and times of the backup's files.
- "Changed" must mean changed content, not merely backed up again: which manifest field shows that is S5.

**After an incremental `backup`** the same comparison runs between the index before the run and the new one:
```
      changes: 310 new, 95 changed, 12 removed files, 2.1 GB
```
- The old index (`Manifest.db`, `Manifest.plist` and the file list) is copied to the stage before `idevicebackup2` starts, still
  encrypted. That is up to a few hundred MB (the big iPhone's `Manifest.db`: 321 MB). It doesn't need snapshots.
- It never asks for a password. With `BACKUP_PASSWORD` set it groups by app. File names never go to the log.
- The totals go into `info.json`, for the `snapshots` list. If it fails: a warning, never a failed backup.

## 8. To find out (spike)
On a copy of the old iPhone 5's image (1 GB) in a separate test folder on Drive.
| # | Question | If not |
|---|---|---|
| S1 | Does a read-only `union` give the first folder's band, for listing **and** reading, under `nfsmount`? | assemble the version locally from the same folders (needs its full size on disk) |
| S2 | Do excludes hide later bands in the mount? | leave them: free space at that time; compare the listing without them |
| S3 | `--backup-dir` on Drive: a server-side move, for `copy` and for `sync`? | move the bands ourselves before the upload |
| S4 | Upload killed between moving a band and replacing it: does `resume` end with both versions exact? | our own move step, recorded in the stage |
| S5 | Which manifest fields show a real change (size, time, digest, file key)? Two real backups of one iPhone | count by size and time |
| S6 | Speed with many versions: listing and mounting through ~25 folders | suggest a maximum; merge old snapshots |

## 9. Safety
- The current bundle is written in the same way and at the same moment as today. The bands it loses are moved, not deleted.
- An unreadable `listing.json` or an unreachable snapshot folder is an error for that version only. `backup` keeps working.
- `.incomplete` set: `--snapshot` refuses, like the other commands.

## 10. Tests
- Three backups, all kept: each version mounts with exactly its original content; also after pruning, after deleting the middle one,
  and after an upload interrupted at each step and resumed.
- A band removed or changed in a snapshot: that version is refused, the current one still works.
- `--max` per image and by setting: `-1`, `0` (also with existing snapshots), `N`, invalid values; no number reused; date lookup, also ambiguous.
- `compare` with and without a password on known changes; the report of `backup` gives the same totals.
- An older version of the tool can still back up and verify the current bundle.

## 11. Decided against
- **Content-addressed storage shared between iPhones.** Each image has its own encryption key, and encrypted iPhone backups use
  random keys per file, so the same photo is stored as different bytes on every iPhone. Nothing would be shared while either
  layer is on. Within one iPhone this spec already shares every unchanged band.
- **`0` = keep all, with a word such as `--max none` for off** (the first draft). Decided 2026-12-30: `-1` = keep all, `0` = off,
  so that `0` means what it says: no old versions.
