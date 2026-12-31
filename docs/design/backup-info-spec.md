# Backup information on Drive, `list`, `delete`

**Status:** spec (2026-12-30) · **Component:** new `ips/info.py`, `ips/remote.py`, `cli.cmd_list`, `cli.cmd_delete` ·
**Used by:** [snapshots-spec.md](snapshots-spec.md), [schedule-spec.md](schedule-spec.md), [compact-spec.md](compact-spec.md)

## 1. Problem
- `list` shows when a band was last uploaded, not when the iPhone was backed up. An old Finder backup imported today
  looks new: the iPhone 11 Pro's backup is from 2021 but was uploaded on 2026-12-27.
- The backup date is inside the encrypted image, so `list` can't get it without attaching every image.
- Removing a backup means deleting folders on Drive by hand.

## 2. Goals
- G1. `list` shows the backup time as well as the upload time, without opening images.
- G2. The information is only a cache: missing, damaged or stale, it never blocks or misleads a backup.
- G3. `delete` removes everything belonging to one backup, and is hard to run by mistake.

## 3. `<UDID>.info.json`
Next to the bundle, keyed by UDID so it survives folder renames, like the `.incomplete` marker. Illustrative:
```json
{"version": 1, "udid": "…", "number": 13, "backup_time": "2027-01-03T19:10:22Z", "upload_time": "2027-01-03T19:41:07Z",
 "name": "iPhone Alex", "product_type": "iPhone16,1", "ios": "27.2.1", "encrypted": true,
 "image_bytes": 134500000000, "used_bytes": 121000000000, "max_snapshots": null}
```
- `backup_time` is `Last Backup Date` from the backup's `Info.plist` (UTC), read while the image is mounted.
  `used_bytes` is the space used inside the image; the difference to `image_bytes` is what `compact` could free.
- `number`, `max_snapshots` and the per-version entries belong to the snapshots spec. `max_snapshots`: `null` = use
  `ISTASH_MAX_SNAPSHOTS`, `-1` = keep all, `0` = snapshots off.
- **Written** by `backup`, `import` and `resume` after the upload, when `.incomplete` is already gone. A failure to write it
  is a warning. `resume` takes the values from the stage, saved there before the upload.
- **Backfill:** `verify` (any depth) writes it for backups that have none. It is a separate small upload after the
  read-only stream has stopped; the image itself is still never written.
- **Stale:** if a band is newer than `upload_time` (an older version of the tool uploaded), the backup time is shown as `?`.
- **Privacy:** it is not encrypted. It adds the iOS version, times and sizes to what the folder name already shows.
  Never file names or app names.
- Unknown keys are kept when rewriting, so older and newer versions of the tool can share a Drive.

## 4. `list`
```
BACKUP                         SIZE      LAST BACKUP       LAST UPLOAD       STATUS  UDID
iPhone Alex (iPhone 11 Pro)    80.3 GB   2021-12-28 23:34  2026-12-27 05:29  ok      00008030-…
```
- Local time. `?` where there is no usable information, with one line at the end: "run `backup` or `verify` to fill in".
- Later milestones add to it: number of snapshots, "mounted", and a hint when `compact` would free a lot.

## 5. `delete NAME|UDID`
1. Resolve the name; exactly one match, as for `mount`. No "all".
2. Take the lock. Refuse while the backup is mounted, or an upload is pending here. With an `.incomplete` marker from
   another Mac: refuse, unless `ISTASH_FORCE=1`.
3. Show what goes: name, last backup, size, number of snapshots. Ask for the iPhone's name to be typed. `--yes` skips it, for
   scripts; without a terminal and without `--yes`, refuse.
4. Delete, in this order: put the `.incomplete` marker, `rclone purge` the bundle, the snapshots, the information file, then the
   marker. An interrupted delete therefore never looks like a usable backup; running it again finishes it.

Google Drive moves deleted files to its trash for about 30 days (rclone's default), and the message says so. Other
remotes delete at once, and the question says that instead. `--snapshot N` comes with the snapshots spec.

An interrupted delete may leave only a marker, snapshots or information, with no bundle to match by name. `delete UDID`
must accept that state.

## 6. Rule change
CLAUDE.md says Drive is only modified during the final upload. It becomes: **the image of a backup** is only modified
during the final upload; besides that, only `delete`, renaming, pruning snapshots and `info.json` write to Drive.

## 7. Relation to the multi-remote spec
- `delete` settles the open question about a `remove` command. With several remotes it becomes `delete NAME@remote`.
- The band list (multi-remote §7) stays a separate file: it is needed for integrity, and this one must stay optional.

## 8. Tests
- `list`: backup time after `backup` and `import`; `?` without, with damaged and with stale information; then filled by `verify`.
- A failed write of the information leaves the backup successful.
- `delete`: a wrong answer, no terminal, a mounted and a pending backup all delete nothing; success removes everything of that
  UDID and nothing of another; interrupted halfway, `backup` refuses and a second `delete` finishes.
