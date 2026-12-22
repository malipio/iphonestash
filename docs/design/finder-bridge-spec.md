# Finder bridge for Google Drive backups

**Status:** proposed, needs re-basing (written against the retired `.sh`; see [MASTER-PLAN.md](MASTER-PLAN.md)) · **Component:** `iphonestash` (`ips/`) · **Depends on:** rclone ≥ 1.65 (`nfsmount`), macOS `hdiutil`

## 1. Problem
Backups made by `iphonestash` live only on Google Drive, inside encrypted sparse-bundle
images. Finder (iPhone → *Manage Backups…* / *Restore Backup…*) only lists backups that exist as
folders in `~/Library/Application Support/MobileSync/Backup/`, so Drive backups are invisible to it.
Today the only way to restore with Finder is `mount` (downloads the whole image) plus a manual copy
into MobileSync.

## 2. Goals
- G1. Drive backups appear in Finder's backup list and in *Restore Backup…*, on demand.
- G2. No full download: data is **streamed**; listing a backup fetches only a few MB.
- G3. **Read-only**: Finder can never modify a Drive backup through the bridge.
- G4. Finder's own local backups keep working, untouched.
- G5. Visible only until unlinked; nothing runs at login.

## 3. Non-goals
- Finder writing to Drive backups, or Finder's *Back Up Now* targeting Drive (write-back).
- Automatic linking at login (launchd agent) — possible later.
- Making Drive backups visible offline.
- Changing the image format.

## 4. User experience
```
$ iphonestash finder-link alex
15:10:02  starting the Google Drive stream mount (read-only)
15:10:04  opening 'iPhone Alex (iPhone 15 Pro)' — 3.1 MB fetched
15:10:05  linked: Finder now lists it as an archived backup from 18 Dec 2026 14:31
          Finder → iPhone → Manage Backups… / Restore Backup…
          Remove with: iphonestash finder-unlink

$ iphonestash finder-status
LINKED BACKUP                      LAST BACKUP        CACHE    STREAM
iPhone Alex (iPhone 15 Pro)      2026-12-18 14:31   212 MB   running (pid 4242)

$ iphonestash finder-unlink
15:40:11  unlinked 'iPhone Alex (iPhone 15 Pro)', stream mount stopped, cache deleted
```

| Command | Behaviour |
|---|---|
| `finder-link [NAME\|UDID …]` | Link the given backups (default: every backup on Drive). Idempotent. |
| `finder-unlink [NAME\|UDID …]` | Unlink the given backups (default: all). Stops the stream mount when nothing is linked. |
| `finder-status` | Linked backups, last backup date, cache size, stream mount state. |

## 5. Architecture
```mermaid
flowchart TB
    drive[("Google Drive<br/>remote:iPhoneBackups/name (model) [UDID].sparsebundle/bands/…")]
    stream["$STAGING/stream/…/folder.sparsebundle"]
    image["$STAGING/UDID/finder/UDID/<br/>Info.plist, Manifest.db, 00…ff/"]
    link["~/Library/Application Support/MobileSync/Backup/UDID-YYYYMMDD-HHMMSS"]
    finder(["Finder"])
    drive -->|"rclone nfsmount --read-only --vfs-cache-mode full<br/>(byte-range streaming, disk cache)"| stream
    stream -->|"hdiutil attach -readonly -nobrowse<br/>(image passphrase from Keychain via stdin)"| image
    link -->|"symlink"| image
    finder -->|"reads"| link
```
- One rclone process serves all linked backups.
- Link name uses Finder's archived-backup pattern `<UDID>-<YYYYMMDD-HHMMSS>` (from *Last Backup
  Date* in `Info.plist`), so it never collides with Finder's own `<UDID>` folder and Finder never
  picks it as the destination of a new backup.

### 5.1 Stream mount
```
rclone nfsmount "$REMOTE:$REMOTE_DIR" "$STAGING/stream" \
  --read-only --vfs-cache-mode full \
  --vfs-cache-dir "$STAGING/stream-cache" --vfs-cache-max-size "$ISTASH_STREAM_CACHE" \
  --dir-cache-time 1m --daemon --log-file "$LOG_DIR/stream.log"
```
PID stored in `$STAGING/stream.pid`. Stopped with `umount` on the mount point, then SIGTERM.

### 5.2 Local state
| Path | Meaning |
|---|---|
| `$STAGING/stream/` | stream mount point |
| `$STAGING/stream-cache/` | rclone VFS cache (sparse files, capped) |
| `$STAGING/stream.pid` | rclone PID |
| `$STAGING/<UDID>/finder/` | read-only mount of that phone's image |
| `$STAGING/finder-links` | one line per link: `<UDID>\t<link path>` |

### 5.3 Settings
| Variable | Default | Meaning |
|---|---|---|
| `ISTASH_STREAM_CACHE` | `10G` | Max size of the stream cache (a restore streams through it) |
| `ISTASH_MOBILESYNC` | `~/Library/Application Support/MobileSync/Backup` | Where links are created (tests use a temp dir) |

## 6. Behaviour details
- **finder-link**
  1. `need_rclone`, `load_pass`; MobileSync must be writable → otherwise error with the Full Disk Access hint.
  2. Clean up stale links (see 7.4).
  3. Start the stream mount if it isn't running (and healthy: mount point listed in `mount`).
  4. For each backup (`resolve_udid`, `find_remote`): refuse if Drive has `<UDID>.incomplete`;
     refuse if a `backup`/`import`/`verify` holds that phone's lock; attach read-only; check
     `<mnt>/<UDID>/Info.plist` exists; create the symlink; record it.
  5. Report bytes fetched (stream cache size before/after).
- **finder-unlink**: for each recorded link: remove the symlink (only if it is a symlink whose target
  is under `$STAGING`), `detach_img` the image, drop the record. When no links remain: unmount the
  stream, stop rclone, delete the cache.
- **Interaction with other commands:** `backup`, `import`, `verify`, `mount`, `resume` for a linked
  phone stop with "linked in Finder — run finder-unlink first". (Uploading new bands under a live
  attach could show Finder a mix of old and new data.)

## 7. Safety and failure handling
1. Only symlinks created by this script are ever removed; real MobileSync folders and unrelated
   links are never touched (checked by type and target prefix, not just by name).
2. Everything is read-only end to end (`--read-only` mount, `hdiutil -readonly`).
3. A failure or Ctrl-C during `finder-link` undoes what that run did (detach, remove its links,
   stop rclone if it started it), via `cleanup()`.
4. **Stale links** (after a restart, crash or logout the targets vanish): `finder-link`,
   `finder-unlink` and `finder-status` remove recorded links whose target is gone. Until then
   Finder may show a broken entry.
5. **Network loss while linked:** reads block, then fail; Finder may hang on the backup list or
   abort a restore. `finder-status` reports an unhealthy mount; `finder-unlink` cleans up.
6. **Mac sleep:** rclone recovers after wake; no special handling.

## 8. Risks to verify first (spike, before implementation)
| # | Question | How to check | If it fails |
|---|---|---|---|
| R1 | Does `rclone nfsmount` work without sudo on this macOS? | run it as the user on the test remote | use `--sudo` (admin password per link) and document it |
| R2 | Does `hdiutil attach -readonly` work on a sparse bundle on the NFS mount, and how much is fetched? | attach a test image, measure the cache | lower expectations for G2, or prefetch bands |
| R3 | Does Finder follow a symlinked backup folder? | user opens Finder → *Manage Backups…* with a test link | stop: alternative needs images that hold the backup at the volume root, mounted at a MobileSync path — separate decision |
| R4 | Does Finder show `<UDID>-<date>` links as archived backups and offer them in *Restore Backup…*? | same | use the plain `<UDID>` name only when Finder has no own backup for that phone |
| R5 | Does a Finder restore work from a read-only backup folder? | test restore to a spare device, or watch for write errors | allow an opt-in writable overlay (changes discarded) |

## 9. Testing
Automated (`finder` integration tests in `tests/test_integration.py`, local rclone remote, `ISTASH_MOBILESYNC` = temp dir):
- link creates `<UDID>-<date>` → `Info.plist` and `Manifest.db` match the reference backup;
- stream cache after linking is much smaller than the image;
- the linked backup is read-only (write attempt fails);
- an existing real `<UDID>` folder and an unrelated symlink are untouched;
- `backup` for a linked phone is refused;
- `finder-unlink` removes the link, the image attach and the rclone process;
- a stale link (target removed, simulating a restart) is cleaned by the next `finder-link`;
- Ctrl-C during `finder-link` leaves no links, attaches or rclone processes.

Manual, on the real Mac: `finder-link alex` → Finder lists the backup in *Manage Backups…* and
*Restore Backup…* (no restore needed) → `finder-unlink` removes it.

## 10. Open questions
- Should `finder-link` warn when the backup is encrypted that Finder will ask for the iPhone backup
  password on restore? (Proposed: yes, one line.)
- Default cache size: 10 GB is enough for browsing; a full restore streams through it in chunks.
  Larger cache = fewer re-downloads if a restore is retried.
