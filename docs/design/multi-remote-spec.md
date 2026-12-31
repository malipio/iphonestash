# Several remotes: choose where a backup goes, list backups from all remotes

**Status:** proposed · **Component:** `iphonestash` (Python version, `ips/`) · **Depends on:** rclone ≥ 1.60 (`smb` backend), [python-port-spec.md](python-port-spec.md)

## 1. Problem
All backups go to one hard-wired rclone remote (`ISTASH_REMOTE`, `ISTASH_REMOTE_DIR`), which in practice
is Google Drive. Wanted:
- back up some or all iPhones to a **local NAS share (SMB or NFS)**: faster, no Drive quota;
- keep seeing, verifying and restoring the **older backups that stay on Google Drive**;
- possibly, later, store one large backup across **several shares**.

## 2. Answers to the questions behind this spec

**Q1. Can Google Drive be replaced by another rclone backend?** Yes. Every remote operation goes
through `rclone <remote>:<dir>` in `ips/remote.py`, and the test suite already runs against an
rclone `local` remote. Caveats, checked with rclone 1.76.1 (`rclone backend features`):

| | Google Drive | SMB (`smb` backend) | NFS |
|---|---|---|---|
| rclone backend | `drive` | `smb`, native, no mount needed | **none**: rclone has no NFS client, only `serve nfs`/`nfsmount` |
| How to use | as now | rclone `smb` remote | mount the export in macOS, then an rclone `alias`/`local` remote on the mount path |
| Checksums | MD5: every band verified on transfer | **none**: transfers compare size and modtime only | via `local`: computed by reading the file over the network (slow), used by `rclone check` only |
| Modtime precision | 1 ms | 1 ms | that of the mount |
| Server-side rename (phone renamed) | yes | yes (`Move`/`DirMove`) | yes (local rename) |
| Special risk | quota, upload limit | silent corruption isn't caught by checksums | **share not mounted → the mount path is an empty folder on the Mac's disk → looks like "no backup yet"** |

The Drive-only rclone flags (`--drive-chunk-size`, `--drive-stop-on-upload-limit`) are ignored by
other backends, but should only be added for `drive` remotes. About 40 messages say "Google Drive".

**Q2. Can backups be read from several backends?** Not today; there is one remote. rclone's
`union` backend can merge several remotes into one view without code changes, but that is
**unsafe** here: two copies of the same phone (same folder name) would be merged band by band into
a corrupt mix of two generations. This spec adds the support to the tool itself (§5).

**Q3. Can one backup span several shares?** Technically yes: a sparse bundle is a folder of
64 MB band files, and an rclone `union` remote with `create_policy = mfs` places each new band on
the share with the most free space. The risk is like RAID-0: if any one share is offline, its bands
are missing, and **a missing sparse-bundle band reads as zeros**, i.e. silent corruption rather
than an error. Deferred (§12). The band list (§7) is the safety net it needs.

## 3. Goals
- G1. Choose the remote for each backup run: `backup --remote nas`.
- G2. `list`, `mount`, `verify` and name lookup work across all configured remotes.
- G3. SMB and NFS shares are supported and documented.
- G4. Moving a phone to another remote is one command and continues incrementally.
- G5. Setups with a single remote behave exactly as today.

## 4. Non-goals
- Mirroring one backup to several remotes in the same run.
- Writing the image in place on the share ("direct mode", like Time Machine). The copy model
  (download → back up → upload) is kept so that a failed run never damages the stored backup.
- Spanning now (only prepared).
- Remembering a remote per device in the config.

## 5. User experience
```
# ~/.config/iphone-gdrive-backup/config
ISTASH_REMOTE=nas                              # default remote for new backups
ISTASH_REMOTES="gdrive nas:Backups/iPhone"     # where to look; entry = remote or remote:path
```
```
$ iphonestash list
BACKUP                           REMOTE                SIZE  LAST UPLOAD          STATUS  UDID
iPhone Alex (iPhone 15 Pro)    nas:Backups/iPhone  112.4 GB  2026-12-20 21:04:11  ok *    00008130-0001…
iPhone Alex (iPhone 15 Pro)    gdrive:iPhoneBackups 110.9 GB 2026-12-18 14:31:02  ok      00008130-0001…
iPhone Jan (iPhone 13)           gdrive:iPhoneBackups  61.0 GB 2026-12-17 09:12:40  ok *    00008110-0002…
(* = newest copy of that iPhone)

$ iphonestash backup --remote nas
21:00:02  === iPhone Jan (iPhone 13, iOS 26.6.2) 00008110-0002…
21:00:03  [1/5] getting the image
21:00:03  no backup on nas:Backups/iPhone yet — starting from the newest copy, on gdrive:iPhoneBackups
21:00:03  downloading 'iPhone Jan (iPhone 13)' from gdrive:iPhoneBackups (61.0 GB)
…
21:31:40  === iPhone Jan: done — on nas:Backups/iPhone as 'iPhone Jan (iPhone 13) [00008110-0002…].sparsebundle'

$ iphonestash mount alex@gdrive     # a specific copy; without @… the newest one
```

| Command | Change |
|---|---|
| `backup [--remote NAME] [UDID…]` | Backs up to NAME (default `ISTASH_REMOTE`). If NAME has no copy of the phone, it starts from the newest copy on another remote. |
| `import [--remote NAME] FOLDER [UDID]` | Imports to NAME. The "would REPLACE" check applies to NAME only. |
| `list` | One row per copy on every remote in `ISTASH_REMOTES`; REMOTE column; newest copy marked. |
| `mount`, `verify`, `unmount` | `NAME` = newest copy; `NAME@remote` = that copy. `verify` without names checks every copy. |
| `resume` | Uploads to the remote recorded in the local stage. |
| `init --remote NAME` | As today, makes NAME the default (`ISTASH_REMOTE`), and also adds it to `ISTASH_REMOTES`. |
| `init --add-remote NAME[:path]` | New: adds a remote to `ISTASH_REMOTES` without changing the default. |

## 6. Architecture

### 6.1 Remote locations
- `Location(remote, dir)` with a label `remote:dir`. `ISTASH_REMOTES` entries are `remote` (dir =
  `ISTASH_REMOTE_DIR`) or `remote:path`. When `ISTASH_REMOTES` is unset, it is just `ISTASH_REMOTE`, i.e.
  today's behaviour. `ISTASH_REMOTE` is added to the list if missing.
- Only the listed remotes are probed, never every rclone remote, so unrelated or slow remotes
  (work buckets, etc.) are left alone.
- The functions in `ips/remote.py` take a `Location` instead of reading `s.remote`/`s.remote_dir`:
  `remote_listing`, `find_remote`, `remote_has`, `remote_bytes`, `rename_remote`, `download`,
  `upload`, `r_path`, `r_marker`. The rclone kind (from `rclone listremotes --long`) decides
  whether the `--drive-*` flags are added.

### 6.2 Finding copies
- `locate(udid)` → `[Copy(location, folder, last_upload)]` over all reachable remotes.
  `last_upload` = newest band modtime (`rclone lsf -R --files-only --format t`, as `list` does
  today), or the band list's `uploaded` time when §7 is in place.
- Two copies of one phone on **one** remote is still an error (as today). Copies on different
  remotes are normal.
- `resolve_udid` accepts `NAME@remote`, where `remote` matches the remote name or the full
  `remote:dir` label. Without `@`, a name must still match one iPhone; it may have several copies.
- An unreachable remote: a warning (one row in `list`, one log line in lookups); the others are
  used. It is fatal only for the remote being written to.
- A remote missing from the list because it's down could hold the newest copy. The backup then
  starts from an older copy. That isn't dangerous (the backup is complete, just less incremental),
  and the log says which copy was used.

### 6.3 Backup to a chosen remote
1. Target = `--remote` or `ISTASH_REMOTE`. It must be reachable (and, with §6a, initialised).
2. If the target holds a copy: as today (rename if the phone was renamed, then download).
3. Otherwise, if another remote holds a copy: download the newest one as the starting point, then
   continue as for a new image (folder name on the target = current label). Without any copy:
   create a new image.
4. Upload, `.incomplete` marker and resume all work on the target only. The stage records the
   target (`remote` file next to `remote-name`) so `resume` uploads to the right place.
5. The source copy is never modified. It stays visible in `list` until removed by hand (see open
   questions).

## 6a. Optional: target marker (`.ips-target`)
- A small file `<dir>/.ips-target` (remote label and creation time), created by `init --remote`
  or `init --add-remote`.
- **Writes are refused when it is missing**: "not initialised — or the share isn't mounted?".
  This closes the NFS/`alias` hole from §2: an unmounted mount point has no marker.
- Created automatically when the folder already holds our backups (existing Drive folders).
- Read commands don't require it.

## 7. Optional: band list (`<UDID>.bands.json`)
Purpose: end-to-end integrity on remotes without checksums (SMB, NFS), and the prerequisite for
spanning.
- **Content:** `{"version": 1, "uploaded": "<ISO time>", "band_size": 67108864, "bands": {"<name>": [size, "<sha256>"]}}`
  covering every file under `bands/`, plus `Info.plist`/`Info.bckup`/`token` at the bundle root.
- **Written** after compact + fsck and before upload. Only files whose size or mtime differ from
  the list that came with the download are hashed (64 MB bands; a 100 GB image re-hashed in full
  is about a minute on the internal SSD). Progress is shown with `Job.progress`.
- **Uploaded** next to the bundle as `<UDID>.bands.json`, keyed by UDID so it survives folder
  renames. Order: bundle sync → band list → delete `.incomplete`.
- **Checked after every download** (backup, mount, verify): names and sizes. A missing or extra
  band is fatal ("the copy on REMOTE is incomplete"). **In `verify`:** also sha256 of every band.
- **Without a list** (older uploads, including every upload by the retired `.sh`): the checks are
  skipped with an info line, and the list is created on the next upload. If bands are newer than
  the list's `uploaded` time (an older version of the tool uploaded later), it's a warning, "band
  list is stale", and not a failure.

## 8. Setting up SMB and NFS

**SMB (recommended: rclone's own `smb` backend):**
```
rclone config create nas smb host=nas.local user=me pass=$(rclone obscure 'secret')
iphonestash init --add-remote nas:Backups/iPhone   # searched from now on (+ marker, §6a)
iphonestash backup --remote nas                      # or: init --remote nas to make it the default
```
It needs no Finder mount, reconnects by itself and works in scheduled runs. No checksums (§2):
enable the band list (§7) and run `verify` now and then.

**NFS (macOS mount + `alias` remote):**
```
# mount: Finder → Go → Connect to Server → nfs://nas.local/volume1/backup
#   or for unattended runs, autofs (/etc/auto_master + a map file), so it mounts on access
rclone config create nasnfs alias remote=/Volumes/backup
```
The target marker (§6a) is what makes this safe. Without it, a share that isn't mounted looks
like an empty backup folder.

## 9. Settings
| Variable | Default | Meaning |
|---|---|---|
| `ISTASH_REMOTE` | `gdrive` | Default remote for `backup`/`import` (unchanged) |
| `ISTASH_REMOTE_DIR` | `iPhoneBackups` | Folder on remotes listed without a path (unchanged) |
| `ISTASH_REMOTES` | `$ISTASH_REMOTE` | Remotes searched by `list`, `mount`, `verify` and name lookup; entries `remote` or `remote:path` |
| `ISTASH_BAND_LIST` | `1` | §7 on/off (if shipped) |

## 10. Behaviour details
- **init --remote NAME**: as today (saves `ISTASH_REMOTE=NAME`), and NAME is added to `ISTASH_REMOTES`.
  **init --add-remote NAME[:path]**: only adds to `ISTASH_REMOTES`. With §6a, both create the marker
  (asking before creating a missing folder).
- **list**: for each location: listing, size, last upload, status (`ok`, `INCOMPLETE upload`,
  `upload pending here`). Newest copy per UDID marked `*`. An unreachable location is listed as
  one row: `remote:dir  UNREACHABLE (rclone exit N)`.
- **backup --remote NAME**: §6.3. The step headers `[1/5]…[5/5]` are unchanged. Messages name
  the location instead of "Google Drive".
- **import --remote NAME**: the "already has a backup … would REPLACE it" check looks only at NAME.
  Copies on other remotes are unaffected and are mentioned in the log.
- **resume**: reads `remote` and `remote-name` from the stage. Stages written by older versions
  (no `remote` file) resume to `ISTASH_REMOTE`, as today.
- **mount / verify**: `NAME` → newest copy (the log says which), `NAME@remote` → that copy.
  `verify` with no arguments verifies every copy on every remote.

## 11. Safety and failure handling
1. Only the chosen remote is ever written to. Copies on other remotes are read-only in every
   command.
2. The `.incomplete` marker, pending-upload and lock rules are unchanged, per remote.
3. An unreachable remote never counts as "no backup": it's reported, and writing to it is refused.
4. With §6a, writing to an unmounted NFS path is impossible.
5. With §7, a missing band (a partial copy, a share that is offline under `union`) is fatal, never
   read as zeros.

## 12. Spanning (future)
Recipe, once §7 is in place:
```
rclone config create span union upstreams="nas1:iphone nas2:iphone" \
  create_policy=mfs action_policy=epall search_policy=ff
iphonestash backup --remote span
```
- `mfs` puts each new band on the share with the most free space. `epall` updates a band wherever
  it already is.
- Safe only with §7: a share that is offline shows up as missing bands, which is fatal.
- Still to do before calling it supported: the behaviour of an offline upstream (spike R2); a
  free-space check per upstream before upload; `rename_remote` (DirMove) across upstreams.

## 13. Risks to verify first (spike)
| # | Question | How to check | If it fails |
|---|---|---|---|
| R1 | Does the `smb` backend return exit 3 for a missing folder or file (`lsf`)? `remote_has` relies on it | `rclone lsf nas:nope` against the NAS | map the backend's "not found" message explicitly |
| R2 | What does `union` do when one upstream is offline: error, or a partial listing? | union of two `local` dirs, one made unreadable | require every upstream to be reachable before using a `union` remote |
| R3 | Does hdiutil care about `<UDID>.bands.json` next to the bundle? | It's outside the bundle, so expected not | n/a |
| R4 | Hashing speed for 100+ GB, and do changed-only hashes stay small? | time a real image | hash in `verify` only, keep size checks after download |
| R5 | Do `.incomplete` marker and modtimes behave on SMB (touch/deletefile, 1 ms precision)? | `rclone touch` / `deletefile` / `lsf --format t` on the NAS | adjust marker handling |
| R6 | Is SMB throughput acceptable for the download/upload model (e.g. 100 GB on 1 GbE ≈ 15 min each way)? | real backup to the NAS | consider `ISTASH_KEEP_LOCAL=1` for NAS users |

## 14. Testing
Automated, new `remotes` integration tests in `tests/test_integration.py` (two rclone `local`
remotes standing in for Drive and the NAS; `FAKE_UDID` for a second phone):
- `backup --remote` puts the backup on the chosen remote only;
- `list` shows copies on both remotes and marks the newest;
- a backup to an empty remote is seeded from the other one and runs in incremental mode;
- `mount` uses the newest copy, and `NAME@remote` overrides it;
- `resume` after an interrupted upload goes to the remote it was started for;
- a remote made unreadable (`chmod 000`) gives a warning row in `list`, while `backup` to the
  other remote still works;
- every existing test passes unchanged (single remote).

Optional parts:
- unmounted `alias` (path removed) → write refused (§6a);
- a band deleted on the remote → download fails (§7);
- one byte flipped in a band → `verify` fails on sha256 (§7).

Unit tests: `ISTASH_REMOTES` parsing; newest selection; `NAME@remote` resolution; band list diff.
Manual: one real backup to an rclone `smb` remote on the NAS, seeded from the Drive copy, then
`verify alex@nas` with `BACKUP_PASSWORD` set.

## 15. Open questions
- ~~Tool name~~: decided on 2026-12-21, `iphonestash` (see MASTER-PLAN). The config path and Keychain
  item keep the old name.
- ~~A `remove NAME@remote` command~~: settled on 2026-12-30 as `delete` ([backup-info-spec.md](backup-info-spec.md)),
  here `delete NAME@remote`. Still open: refuse the only or newest copy without `ISTASH_FORCE=1`?
- Ship §6a and §7 together with the switch, or later? (Proposed: §6a with the switch, because NFS
  is unsafe without it; §7 right after.)
