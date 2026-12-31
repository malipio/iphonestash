# `restore` command

**Status:** spec (2026-12-20), needs a spike (R1–R3) · **Component:** `cli.cmd_restore`,
`workflow.restore_one`, `device.py` · **Depends on:** [streamed-mount-spec.md](streamed-mount-spec.md)

## 1. Problem
The tool has no `restore` command. Today you run `mount` (a full download), then copy an
`idevicebackup2` command line from its message and fill in the target UDID by hand. A backup you
can't restore easily is worth little, and a test restore now and then is the only full proof that a
backup works.

## 2. Goals
- G1. `restore NAME|UDID --to IPHONE` restores a backup to a connected iPhone in one command.
- G2. No full download first: it reads the backup over the read-only stream (streamed mount).
- G3. Nothing it does can reach Drive. Drive and the Mac are clean afterwards, whatever happens.
- G4. Hard to run by mistake: restoring replaces everything on the target iPhone.
- G5. After milestone 1e, `--snapshot N` restores an older version ([snapshots-spec.md](snapshots-spec.md)).
- G6. Never touch `~/Library/Application Support/MobileSync` (Finder restore stays with the Finder
  bridge, milestone 8).

## 3. How it works
1. Resolve the backup (as `mount`) and the target iPhone: name or UDID, connected over USB, paired
   and trusted (`idevice_id -l`, `ideviceinfo`). Refuse an unknown or disconnected target.
2. Confirm: "Restore '<backup name>', last backed up <date>, to '<iPhone name>'? This replaces
   everything on that iPhone. Type the iPhone's name to continue." `--yes` skips it (for scripts).
3. Same refusals as `mount` (lock, pending upload, `.incomplete` on Drive, already mounted by
   `mount`). Then a streamed mount owned by this run (no `stream.kept`): `Job` tears it down on any
   exit, including Ctrl-C.
4. `idevicebackup2 -u <TARGET> -s <BACKUP-UDID> -i restore --system --settings <mnt>`, output teed
   to `<log_dir>/<UDID>-restore-<stamp>.log`. `-i` lets idevicebackup2 ask for the backup password
   itself: the tool never puts it in argv or the environment (`child_env()` strips
   `BACKUP_PASSWORD`).
5. Detach, stop rclone, delete cache and shadow. Report duration and the amount read from Drive.

`ISTASH_MODE=download` restores from a downloaded local image instead (needs the disk).

## 4. Failures
| Failure | iPhone | Drive | This Mac |
|---|---|---|---|
| Before idevicebackup2 starts (refusal, not confirmed, mount fails) | untouched | unchanged | clean |
| During the restore (cable, Drive, Ctrl-C, out of disk) | as idevicebackup2 leaves it; usually run `restore` again | unchanged | clean |
| Find My is on, iPhone locked, not trusted | untouched | unchanged | clean; the tool explains idevicebackup2's error in plain words |
| Hard crash | as above | unchanged | the next command clears the stale mount |

## 5. To find out (spike)
| # | Question | How | If not |
|---|---|---|---|
| R1 | Does `idevicebackup2 restore` write into the backup folder? | restore to a spare iPhone; look at the shadow file | if not, `-readonly` without a shadow would do |
| R2 | Restore speed over the stream vs from a local image (`--buffer-size`, `--vfs-read-ahead`) | same restore, both ways | tune flags; `ISTASH_MODE=download` stays the fallback |
| R3 | Does the restored iPhone come up with the data (apps, photos, messages) and ask for the right passwords? | check the spare iPhone after the restore | investigate before shipping |

The test restore needs a spare iPhone that can be wiped. A newer iOS backup can't be restored to an
iPhone on an older iOS, so the source must match: the old iPhone 5's backup is the realistic candidate.

## 6. Code
- `cli.py`: `cmd_restore` (`--to`, `--yes`), help text; `mount` message points to `restore`.
- `workflow.restore_one(s, job, udid, target)`.
- `device.py`: find a connected target by name or UDID.

## 7. Tests
- Integration with a fake `idevicebackup2` that records its arguments and reads the backup:
  restores from the stream; needs `--to`; refuses an unknown or disconnected target; asks for the
  confirmation and stops on a wrong answer; `--yes` skips it; the password never appears in argv or
  the environment; Ctrl-C mid-restore leaves nothing mounted or running; Drive unchanged.

## 8. Open questions
- A non-system restore (`--no-system`, apps' data only)? Proposed: no, until someone needs it.
- Restoring to the iPhone the backup came from is the common case: the confirmation shows the backup
  date prominently. Enough, or also require `--to` to differ from a "newer" backup on Drive?
  Proposed: the date is enough.
