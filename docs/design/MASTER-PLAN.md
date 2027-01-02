# Master plan

Index of all specs for `iphonestash`, the decisions taken so far, and the order of work.

User documentation: the [README](../../README.md) is the front page; the reference is in
[usage](../usage.md), [configuration](../configuration.md), [verifying](../verifying.md),
[restore and import](../restore-and-import.md), [disk and quota](../disk-and-quota.md),
[troubleshooting](../troubleshooting.md), [how it works](../how-it-works.md) and [development](../development.md).

## Specs
| Spec | Status | Depends on | Summary |
|---|---|---|---|
| [python-port-spec.md](python-port-spec.md) | **done**: the `.sh` was retired on 2026-12-20 | n/a | Python rewrite with the same commands, settings, Keychain item, staging, locks and remote layout as the old `.sh`; now the only implementation |
| [streaming-spec.md](streaming-spec.md) | **implemented** 2026-12-20, default `ISTASH_MODE=stream` | python-port | Attach the image on Drive through `rclone nfsmount`; keep writes in a local cache, upload only the changed bands; no full download, little local disk |
| [streamed-verify-spec.md](streamed-verify-spec.md) | **implemented** 2027-01-02, except the PASS/FAIL rules, to be decided from evidence | streaming | `verify` over a read-only stream, every file, `--depth image/index/files/full`; `verify --local FOLDER` replaces `check`; investigates the false failures |
| [streamed-mount-spec.md](streamed-mount-spec.md) | spec, extended 2026-12-30, needs a spike (M1–M2) | streamed-verify | `mount` over a read-only stream, ready in about a minute; `mount` lists mounts; `unmount -a`; `download NAME --to FOLDER` |
| [restore-spec.md](restore-spec.md) | spec 2026-12-20, needs a spike incl. a test restore (R1–R3) | streamed-mount | New `restore NAME --to IPHONE` command: confirmation, restore over the stream, password typed into idevicebackup2 |
| [backup-info-spec.md](backup-info-spec.md) | spec 2026-12-30 | streaming; backfill needs streamed-verify | `<UDID>.info.json` on Drive; `list` shows the backup time; `delete NAME` |
| [snapshots-spec.md](snapshots-spec.md) | spec 2026-12-30, needs a spike (S1–S6) | backup-info, streamed-mount | Every backup kept as a numbered version, costing only its replaced bands; `snapshots`, `--snapshot N`, `compare`; `backup` reports its changes |
| [schedule-spec.md](schedule-spec.md) | spec 2026-12-30, needs a spike (T1–T4) | backup-info | LaunchAgent that runs `backup --due` hourly; reminds to enter the passcode, retries |
| [compact-spec.md](compact-spec.md) | spec 2026-12-30; band spike done, gap reservation approved; streaming the first backup approved, needs a spike (F1–F3); statistics and file history **implemented** 2026-12-31, H1 answered | backup-info | Fewer changed bands per run (gap reservation, 16 MB bands); run statistics and file history; `compact NAME`; first backup and `import` without a full local copy |
| [multi-remote-spec.md](multi-remote-spec.md) | proposed | python-port | Choose the remote per backup (`backup --remote nas`); `list`/`mount`/`verify` across all remotes; SMB and NFS shares; optional target marker and band list; spanning prepared |
| [finder-bridge-spec.md](finder-bridge-spec.md) | proposed, **needs re-basing** | python-port, multi-remote | Show remote backups in Finder's backup list via a read-only stream mount. Written against the retired `.sh` and one Drive remote: must be re-based on the Python tool and become per-remote, and an SMB/NFS remote can attach the image straight from the share without the `nfsmount` stream |
| Spanning one backup across shares | future, a section of [multi-remote-spec.md §12](multi-remote-spec.md#12-spanning-future) | multi-remote incl. band list | rclone `union` with `create_policy = mfs`; safe only with the band list, because a missing band reads as zeros |

## Decisions log
| Date | Decision | Why |
|---|---|---|
| 2026-12-18 | Rewrite in **Python** (standard library only), not Go/Rust/C | The tool mostly runs other programs; the checker is already Python; no dependencies to install |
| 2026-12-18 | **Side-by-side cutover**: `.sh` untouched until the Python version has done real backups (superseded on 2026-12-20) | Real backups run from the `.sh` |
| 2026-12-18 | Several remotes as a **simple switch**: choose the remote at backup time, list from all remotes | Simpler than named targets, read-only lists or per-device config; also covers migrating from Drive to a NAS |
| 2026-12-18 | Keep the **copy model** (download → back up → upload) for NAS remotes too | A failed run never damages the stored backup; in-place writing would need NAS snapshots |
| 2026-12-18 | **No mirroring** to several remotes per run | Not needed now |
| 2026-12-18 | **Spanning deferred**; build the band list first | RAID-0-like risk; the band list turns missing bands into an error |
| 2026-12-20 | **Retire the `.sh` now**, before the real-world check of the Python version; delete `backup_check.py` (not a wrapper) | One implementation to maintain; `check` and `python3 -m ips.checker` cover the standalone checker |
| 2026-12-20 | **Stream the image instead of downloading it** (`ISTASH_MODE=stream`, default); `download` stays for compacting and as a fallback | Downloading 117 GB took ~1.5 h per run and needed that much disk; the spike read 0.6 GB and kept 10 GB for the same backup, with Drive untouched until the upload |
| 2026-12-20 | Streaming: **32 GB soft limit, 2 GB hard reserve**; running low stops the run with nothing uploaded | Disk space is short; a failed run must never leave Drive or the Mac inconsistent |
| 2026-12-20 | **Streamed `verify`**, MD5 pass last and skippable (`--no-md5`) | `verify` of the big iPhone refused for lack of disk (needed ~140 GB, 129 GB free); quick checks should fail fast |
| 2026-12-20 | **Streamed `mount` and a `restore` command**, after streamed verify | Browsing or restoring shouldn't need a 117 GB download; writes go to a shadow file that's thrown away |
| 2026-12-20 | **Python tooling for development**: uv, pytest, ruff (`pyproject.toml`, dev dependencies only); the bash test runner and fake tools rewritten in Python | No shell scripts left; the tool itself stays standard-library only |
| 2026-12-21 | **Tool renamed to `iphonestash`**, settings prefix `IDB_*` → `ISTASH_*` (no fallback); Keychain item, config path, staging and logs keep the old name (`config.LEGACY_ID`) | No longer Drive-only; short; free on PyPI, Homebrew, npm, GitHub and as a .com. Nobody else uses the tool yet, so no compatibility shim |
| 2026-12-21 | **README rewritten as a short front page**; the reference moved to `docs/` pages | The README is the repository's GitHub page |
| 2026-12-30 | **`verify` checks every file; no sampling.** `--depth` chooses the parts, default `full` | A sample proves little; the choice that matters is which parts to check |
| 2026-12-30 | **`check FOLDER` becomes `verify --local FOLDER`** | A bare path can have the same name as a backup on Drive |
| 2026-12-30 | **PASS/FAIL rules for size differences are decided by the user**, after the evidence from real backups | The cause of the false failures isn't known yet |
| 2026-12-30 | **CommonCrypto instead of `openssl`** in the checker, no fallback | Checking every file needs it to be fast; part of macOS, so no dependency |
| 2026-12-30 | **Snapshots:** keep all by default, maximum per image, identified by a number shown with the date; replaced bands kept on Drive | Costs only what changed; the current backup stays as it is |
| 2026-12-30 | **Snapshot maximum: `-1` = keep all (default), `0` = snapshots off**, `N` = keep the newest N; same values for `--max` and `ISTASH_MAX_SNAPSHOTS` | `0` means what it says, no old versions; no special word needed |
| 2026-12-30 | **A first backup or `import` may upload during the run**, only while Drive has no backup of that iPhone, and with `.incomplete` set until all checks pass | Needs no full local copy; nothing on Drive can be damaged, because nothing was there. Every other run keeps the "only the final upload" rule |
| 2026-12-30 | **`download NAME --to FOLDER`** writes the plain backup folder, not the image | Usable by Finder and other tools; same form as `restore` |
| 2026-12-30 | **No re-bundling of files that change together**; collect statistics instead (superseded on 2026-12-31 by gap reservation) | At most ~0.3–0.7 GB saved per run so far; the later spike showed that these runs weren't typical (compact §2) |
| 2026-12-30 | **16 MB bands for new images** instead of 64; the HFS+ journal stays | Halves the upload of a small run once gaps are reserved; 8 MB adds little and means twice the files (compact §2) |
| 2026-12-31 | **Reserve the small free gaps in the image during a backup**, before snapshots | New files land together instead of scattered: a small run in the spike fell from 3.9 GB to 0.8 GB, with 16 MB bands to 0.4 GB (compact §2). Files that change together end up together by themselves |
| 2026-12-31 | **Record which files each run changed, inside the encrypted image**; only totals in `stats.jsonl`. No placement by how often files change until ~10 real runs | Can't be collected afterwards; the file IDs aren't anonymous, so they stay encrypted (compact §3) |
| 2026-12-30 | **No storage shared between iPhones** (content-addressed) | Both encryption layers make equal files different on every iPhone (snapshots §11) |

## Milestones
| # | Milestone | Spec | Done when |
|---|---|---|---|
| 1 | Real-world check of the Python version | python-port §7, streaming §7 | `list`, `verify` and one streamed `backup` against the real remote succeed (backups made by the old `.sh` continue incrementally). 2026-12-20: streamed backups done for an old iPhone 5 and a big iPhone (117 GB, USB, 34 min); still to do: `verify` of the big iPhone with the backup password, which needs milestones 1a2–1a3 |
| 1a1 | Run statistics and file history | compact §3 | H1 answered; tests pass; one real backup has written both. **Done** 2027-01-02: both listings of a big iPhone take 37 s together; real backups of two iPhones wrote their statistics, and the history of one was compared with its backup |
| 1a2 | Streamed `verify` with `--depth` and `--local`, plus the evidence for the false failures; PASS/FAIL rules unchanged | streamed-verify except the rules of §5 | tests pass; the evidence from the iPhone 6 backup is reviewed by the user. Implemented 2027-01-02, tests pass; **still to do:** the user runs it on the iPhone 6 backup, then the big iPhone |
| 1a3 | PASS/FAIL rules | streamed-verify §5 | the user has confirmed the rules; tests pass; `verify` of the big iPhone with the backup password passes on this Mac |
| 1b | Streamed `mount`, `mount` list, `unmount -a`, `download --to` | streamed-mount | M1–M2 answered; tests pass |
| 1c | `restore` command | restore | R1–R3 answered with a test restore to a spare iPhone; tests pass |
| 1d | Backup information, `list`, `delete` | backup-info | tests pass; `list` shows the backup time of every real backup |
| 1d2 | Gap reservation, 16 MB bands | compact §2 | B4–B5 answered; tests pass; `stats.jsonl` of real runs shows fewer changed bands |
| 1e | Snapshots, `compare`, change report | snapshots | S1–S6 answered on Drive; tests pass; two real versions of one iPhone mounted and compared |
| 1f | Scheduled backups | schedule | T1–T4 answered; one real cycle over Wi-Fi |
| 1g | `compact`; streamed first backup and `import` | compact | tests pass; F1–F3 answered, or the second part dropped |
| 2 | ~~Choose the tool name~~ **done 2026-12-21**: `iphonestash` | n/a | Name decided; the config path and Keychain item stay the same (or are migrated) |
| 3 | ~~Retire the `.sh`~~ **done 2026-12-20** | python-port §7 | `.sh` and `backup_check.py` deleted; tests ported to pytest |
| 4 | Multi-remote spike | multi-remote §13 | R1–R6 answered on the real NAS |
| 5 | Remote switch + target marker | multi-remote §5–6a | `remotes` tests pass; existing tests unchanged |
| 6 | Band list | multi-remote §7 | integrity tests pass; `verify` checks sha256 |
| 7 | SMB/NFS documentation | multi-remote §8 | section in `docs/usage.md`; one real NAS backup verified |
| 8 | Re-base the Finder bridge | finder-bridge | spec updated to Python + several remotes, then implemented (R1/R2 answered by the streaming spike: `nfsmount` runs without sudo, hdiutil needs `-o locallocks`; reuse `ips/stream.py`) |
| 9 | (optional) Spanning | multi-remote §12 | union spike passed; free-space check per upstream |

How a milestone is implemented (own session and worktree, review, pull request): [development.md](../development.md#implementing-a-milestone).

Order: 1a1 first (history can't be collected afterwards), then 1a2 (the backup with the false failures exists only on Drive, so it
needs the streamed `verify`) and 1a3, then 1b–1g. 1b needs only 1a2, so it needn't wait for the decision in 1a3.
1d2 comes before 1e, because every snapshot keeps the bands a run replaced. 1f needs only 1d, so it can move ahead of 1e. 1c needs a spare iPhone that may be wiped; it doesn't hold up 1d.

Milestone 2 comes before 5 because the multi-remote work rewrites about 40 user-facing messages
("Google Drive" → the remote's name). Doing it after the rename avoids doing it twice. (Milestone 3
was done first, so there is no `.sh` left to ignore `--remote`/`ISTASH_REMOTES`.)

## Open decisions
- **PASS/FAIL rules of `verify`** for files that differ from the manifest: after the evidence
  ([streamed-verify-spec.md §5](streamed-verify-spec.md#5-the-false-failures-evidence-first-then-rules)).
- **Ship order of the target marker and the band list** (multi-remote §15; proposed: marker
  together with the switch, band list right after).
- **`restore`** options (non-system restore, confirmation text), see
  [restore-spec.md §8](restore-spec.md#8-open-questions).
- **Finder bridge**: its own open questions (encryption warning, cache size), see
  [finder-bridge-spec.md §10](finder-bridge-spec.md#10-open-questions).
