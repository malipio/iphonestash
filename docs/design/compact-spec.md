# Fewer changed bands, reclaiming space, and streaming the first backup

**Status:** spec (2026-12-30); §2 spike done, gap reservation approved, B4–B5 to check first; §3 implemented 2026-12-31 (`ips/stats.py`), H1 answered 2027-01-02; §5 approved, needs a spike (F1–F3) · **Component:** `cli.cmd_compact`, `workflow.py`, new
`ips/stats.py` · **Depends on:** [backup-info-spec.md](backup-info-spec.md)

## 1. Problem
- Streamed runs never compact, so space freed inside the image stays on Drive.
- From the second incremental run on, a small backup can change dozens of bands (§2).
- The first backup and `import` still need the whole image on this Mac: an 80 GB import was refused with 40 GB free.

## 2. Fewer changed bands per run
The idea was to put files that change together into the same bands. Nothing has to be predicted or moved for that: it is enough
to control **where each run writes its new files**.

### Real runs: tidy, but nearly all of them the first after the image was made
Bands by the date they were last written on Drive, against the bytes received in the logs:

| Run | New data (files + `Manifest.db`) | Uploaded | File system bands | Other bands |
|---|---|---|---|---|
| Big iPhone, 2026-12-20 | ~9.3 GB | 9.7 GB, 145 | 5 | 140: 103, 958, 1801, 1959–2095 |
| iPhone 14 Plus, 2026-12-26 | ~0.42 GB | 0.91 GB, 14 | 5 | 9: 103, 105, 457, 459–464 |
| Old iPhone 5, 2026-12-23 | ~0.01 GB | 0.32 GB, 7 | 3 | 4: 103, 106, 107, 109 |

Bands 3–5 hold the allocation bitmap, journal, extents and attributes files, 49–50 the catalog. Only a few MB in them change,
but each costs a whole band: ~200–335 MB in every run.

### Spike (2026-12-30): later runs scatter
Synthetic backups on local encrypted images (1 TB, 5 GB of data, 20,900 files), 8–10 runs in a row. Each run received ~220 MB:
mostly the same ~120 files, some others, some new ones, and a new 140 MB `Manifest.db`. Average upload, without the first run:

| Bands | As today | Gaps reserved | Free space left in gaps at the end |
|---|---|---|---|
| 64 MB (today) | **3.9 GB** (2.9–4.4) | 0.81 GB (0.52–1.0) | 0.87 GB, still growing |
| 16 MB | 1.9 GB (1.4–2.3) | **0.38 GB** (0.33–0.43) | 0.54 GB, growing slowly |
| 8 MB | 1.2 GB (0.9–1.5) | 0.35 GB (0.32–0.38) | 0.40 GB |

- **Cause:** after every mount HFS+ allocates from the same early position again, so a run fills the small gaps that
  replaced files left all over the image. The first run after a fresh image finds no gaps and is tidy, like the real runs above.
- All images passed `fsck_hfs`, and all files were identical after attaching again.
- **Limits:** synthetic data on a local disk, not through the rclone mount. How much a real iPhone scatters is not measured (B4).

### Reserving the gaps (approved 2026-12-31, ships before snapshots)
After attaching, before `idevicebackup2`:
1. Read the volume header and allocation bitmap from the raw device (32 MB for a 1 TB image, part of band 3).
2. Keep every free area that covers a whole band, and the free end of the volume. Reserve all other gaps for an open file
   `.filler`: `fcntl(F_PREALLOCATE)` with `F_ALLOCATECONTIG | F_ALLOCATEALL`, `F_VOLPOSMODE` and the gap's position. This writes no
   data, only bitmap and catalog entries. It took under 1 s for 330 gaps.
3. Last, reserve one block at the start of the lowest wholly free band, so that HFS+ goes on from there. Without this step new
   files always went to the end, and the image grew by ~200 MB per run.
4. After the backup: write the file history (§3), close and delete `.filler`, then check and detach as today.

A run's files then lie together. When most of them are replaced by a later run, whole bands become free and are used again.
- It is only an optimisation: if any step fails, log it, delete `.filler` and back up as today.
- A crash loses nothing: the changes of a failed run are discarded anyway. A `.filler` found after attaching is deleted.
- It works for existing images as they are, in stream and download mode.
- Dead space in the gaps is the price; §4 removes it.

### Smaller bands
- **`ISTASH_BAND_MB` default 64 → 16** for new images: with the gaps reserved it halves the upload again (0.81 → 0.38 GB).
- Not 8: it saves only another ~30 MB per run, and Drive takes ~2 new files per second. A 117 GB image is ~1,900 files at 64 MB,
  ~7,500 at 16 MB (about 1 h for creating them, within an upload of several hours) and ~15,000 at 8 MB.
- An existing image keeps its band size until `compact NAME --rebuild` (§4).
- **The journal stays.** Without it a run was only ~50 MB smaller, and the image grew faster (91 new bands of 16 MB in 10 runs instead of 50).

| # | To find out | How |
|---|---|---|
| B4 | How scattered are the gaps in the real images, and how much does a run save? | free-space map of a real image over a read-only stream; band numbers from §3 |
| B5 | Does `F_PREALLOCATE` behave the same through the rclone mount, and what does it make rclone fetch? | the same spike with an rclone `local` remote |

Tests: ten runs in a row with the fake iPhone; the last one changes few bands beyond its data; the contents are identical; no `.filler`
is left; with the reservation made to fail, the backup still succeeds.

## 3. Statistics and file history
Both ship first, as milestone 1a1, because data arrives only with each backup and can't be collected afterwards.

### Totals: `stats.jsonl`
One line per run in `<log_dir>/stats.jsonl`, written just before
the upload: time, version, UDID, kind of run, duration, files received, bands new and rewritten
with their numbers, band size, gaps reserved, bytes to upload, image size, space used inside it. It is plain text on this Mac, so it
holds no file IDs, file names or app names.
- Band numbers are decimal. `kind` is `stream`, `download`, `first` (a new image) or `import`. A number that couldn't be found out is
  `null`. `gaps_reserved` is 0 until §2 is implemented.
- `time` is the start of the run, and `duration_secs` ends where the upload starts. A failed run writes no line. An interrupted upload has
  its line already, so `resume` adds none.

### Which files changed: inside the encrypted image
One file per run, `.iphonestash/history/<UTC time>.jsonl.gz`, at the top of the volume next to the `<UDID>` folder:
- First line: format version, version of the tool, kind of run, band size.
- Then one line per file that is new, replaced or deleted: ID, old size, new size. The estimate is 10–50 KB for a typical run.
- **ID** = the file's name in the backup, a hash of its app domain and path. No backup password is needed. It isn't anonymous
  (the hashes of well-known files are public), which is why it stays inside the encryption.

How:
1. After attaching, list the backup folder: name, size, inode. After the backup, list it again and compare. A replaced file has a
   new inode even when its size is the same. The modification time is compared too: `idevicebackup2` may rewrite a file such as
   `Info.plist` in place, with the same inode.
   - Listing a folder updates its access time, which changed 4 more bands of 1 MB in a test with 20,480 files. The listing turns that off
     for its thread (`setiopolicy_np`).
   - Each listing logs its duration and how much rclone's cache grew (H1).
2. Write the history before `.filler` is deleted (§2), or it would land in an old gap and change one more band.

- It travels with the backup, works from any Mac, and a failed run leaves nothing behind. All of it is kept.
- The backup folder itself isn't touched. `download --to` and `restore` leave the history out; `compact --rebuild` copies it.
- `import` starts an empty history.
- Used for: replaying real changes in the spike of §2 to compare placements, the copy order of `--rebuild` (§4), and explaining a large backup.
- **Not planned yet: placing files by how often they change.** In the spike better placement could save at most ~57 MB of 375 MB per
  run. Decide after about 10 real runs of one iPhone, from its history.

A failure to write either one is logged and never fails a backup.

| # | To find out | If not acceptable |
|---|---|---|
| H1 | How long do the two listings take over the stream for a big iPhone, and what do they fetch? | only the listing after the backup: files whose creation time is after the start of the run (no deletions, no old sizes) |

**H1 answered 2027-01-02: both listings stay.** Streamed backups of real iPhones:

| iPhone | Files | Listing before the backup | Listing after it | Run up to the upload |
|---|---|---|---|---|
| big iPhone | 166,641 → 167,624 | 37.0 s, 106 MB fetched | 0.4 s, nothing fetched | 696 s |
| old iPhone 5 | 1,876 → 1,807 | under 0.1 s, 1 MB fetched | under 0.1 s, nothing fetched | 207 s |

The listings take about 5% of the big iPhone's time before the upload. In return, the history has the deletions and old sizes.

Tests: the history of a run equals the known changes of the fake iPhone (new, replaced with the same size, deleted); no ID appears in
`stats.jsonl` or the logs we write; a history that can't be written doesn't fail the backup; a failed run adds none.

## 4. `compact NAME`
1. Refuse on battery (`hdiutil compact` does), without disk for the whole image, or in the states `verify` refuses.
2. Download, `hdiutil compact`, `fsck_hfs`, upload with the usual markers: the existing functions of download mode, without the
   iPhone.
3. Report the size before and after.

- `list` suggests it when `image_bytes` − `used_bytes` is over 10% of the image and over 5 GB.
- **`--rebuild`**: instead of `hdiutil compact`, create a new image with the current `ISTASH_BAND_MB`, copy the backup into it with
  `ditto` and compare every file, as `import` does, and copy the history (§3); then upload it in place of the old one. It removes all gaps and changes the band
  size, but uploads the whole image and needs disk for two copies. Best done before the first snapshot: afterwards the old image
  stays on Drive as a full-size snapshot. (`hdiutil convert` was tried: it wrote nothing in 7 minutes for 0.2 GB of data.)
- With snapshots, the dropped bands move to the newest snapshot. Drive's quota falls only when that one is deleted, and
  `compact` says so.
- Not streamed: compacting deletes bands, and a deletion on the stream mount reaches Drive at once.

## 5. Streaming the first backup and `import`
There is no smaller way than uploading during the run: all the data is new. That breaks the rule that Drive is only modified by the
final upload. **Exception, approved 2026-12-30:** only while Drive has no backup of that iPhone.
1. Create an empty image locally (small), set `.incomplete`, upload it.
2. Mount it through rclone **with** write-back, cache capped at `ISTASH_STREAM_LIMIT`; back up or copy into it.
3. Detach, wait until rclone has uploaded everything, then check over a fresh read-only stream (`fsck_hfs`, contents; for `import`
   also every file against the source).
4. Only then remove `.incomplete`.

A failure deletes the partial image from Drive, or leaves it marked. It never replaces anything, because nothing was there.
`import` over an existing backup keeps the local way.

| # | To find out | If not |
|---|---|---|
| F1 | How often are bands such as the file system's catalog uploaded again? | longer write-back delay |
| F2 | Does the capped cache slow the backup until the iPhone gives up, at 6 MiB/s upload? | keep the local way for backups, stream only `import` |
| F3 | How to know for certain that rclone has uploaded everything? | compare the cache's metadata with a listing, as streamed backups do |

## 6. Tests
- `compact`, also with `--rebuild` (new band size): the image is smaller, contents identical; refusals; an interrupted upload is resumed; with snapshots, the previous version
  is still exact.
- First backup and import: interrupted at each step, never usable without `.incomplete` gone; the result equals the source.
