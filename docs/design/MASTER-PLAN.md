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
| [streamed-verify-spec.md](streamed-verify-spec.md) | spec 2026-12-20 | streaming | `verify` over a read-only stream: fsck, mount and content check first (minutes), then every band's MD5 read from Drive without touching disk; `--no-md5` for a quick verify |
| [streamed-mount-spec.md](streamed-mount-spec.md) | spec 2026-12-20, needs a spike (M1–M2) | streamed-verify | `mount` over a read-only stream with a discarded shadow file, ready in about a minute, no full download |
| [restore-spec.md](restore-spec.md) | spec 2026-12-20, needs a spike incl. a test restore (R1–R3) | streamed-mount | New `restore NAME --to IPHONE` command: confirmation, restore over the stream, password typed into idevicebackup2 |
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
| 2026-12-20 | **Retire the `.sh` now**, before the real-world check of the Python version; delete `backup_check.py` (not a wrapper) | One implementation to maintain; `check` and `python3 -m idb.checker` cover the standalone checker |
| 2026-12-20 | **Stream the image instead of downloading it** (`ISTASH_MODE=stream`, default); `download` stays for compacting and as a fallback | Downloading 117 GB took ~1.5 h per run and needed that much disk; the spike read 0.6 GB and kept 10 GB for the same backup, with Drive untouched until the upload |
| 2026-12-20 | Streaming: **32 GB soft limit, 2 GB hard reserve**; running low stops the run with nothing uploaded | Disk space is short; a failed run must never leave Drive or the Mac inconsistent |
| 2026-12-20 | **Streamed `verify`**, MD5 pass last and skippable (`--no-md5`) | `verify` of the big iPhone refused for lack of disk (needed ~140 GB, 129 GB free); quick checks should fail fast |
| 2026-12-20 | **Streamed `mount` and a `restore` command**, after streamed verify | Browsing or restoring shouldn't need a 117 GB download; writes go to a shadow file that's thrown away |
| 2026-12-20 | **Python tooling for development**: uv, pytest, ruff (`pyproject.toml`, dev dependencies only); the bash test runner and fake tools rewritten in Python | No shell scripts left; the tool itself stays standard-library only |
| 2026-12-21 | **Tool renamed to `iphonestash`**, settings prefix `IDB_*` → `ISTASH_*` (no fallback); Keychain item, config path, staging and logs keep the old name (`config.LEGACY_ID`) | No longer Drive-only; short; free on PyPI, Homebrew, npm, GitHub and as a .com. Nobody else uses the tool yet, so no compatibility shim |
| 2026-12-21 | **README rewritten as a short front page**; the reference moved to `docs/` pages | The README is the repository's GitHub page |

## Milestones
| # | Milestone | Spec | Done when |
|---|---|---|---|
| 1 | Real-world check of the Python version | python-port §7, streaming §7 | `list`, `verify` and one streamed `backup` against the real remote succeed (backups made by the old `.sh` continue incrementally). 2026-12-20: streamed backups done for an old iPhone 5 and a big iPhone (117 GB, USB, 34 min); still to do: `verify` of the big iPhone with the backup password, which needs milestone 1a |
| 1a | Streamed `verify` | streamed-verify | tests pass; `verify` of the big iPhone with the backup password passes on this Mac |
| 1b | Streamed `mount` | streamed-mount | M1–M2 answered; tests pass |
| 1c | `restore` command | restore | R1–R3 answered with a test restore to a spare iPhone; tests pass |
| 2 | ~~Choose the tool name~~ **done 2026-12-21**: `iphonestash` | n/a | Name decided; the config path and Keychain item stay the same (or are migrated) |
| 3 | ~~Retire the `.sh`~~ **done 2026-12-20** | python-port §7 | `.sh` and `backup_check.py` deleted; tests ported to pytest |
| 4 | Multi-remote spike | multi-remote §13 | R1–R6 answered on the real NAS |
| 5 | Remote switch + target marker | multi-remote §5–6a | `remotes` tests pass; existing tests unchanged |
| 6 | Band list | multi-remote §7 | integrity tests pass; `verify` checks sha256 |
| 7 | SMB/NFS documentation | multi-remote §8 | section in `docs/usage.md`; one real NAS backup verified |
| 8 | Re-base the Finder bridge | finder-bridge | spec updated to Python + several remotes, then implemented (R1/R2 answered by the streaming spike: `nfsmount` runs without sudo, hdiutil needs `-o locallocks`; reuse `idb/stream.py`) |
| 9 | (optional) Spanning | multi-remote §12 | union spike passed; free-space check per upstream |

Milestone 2 comes before 5 because the multi-remote work rewrites about 40 user-facing messages
("Google Drive" → the remote's name). Doing it after the rename avoids doing it twice. (Milestone 3
was done first, so there is no `.sh` left to ignore `--remote`/`ISTASH_REMOTES`.)

## Open decisions
- **`remove NAME@remote`**: a command to delete old copies (multi-remote §15).
- **Ship order of the target marker and the band list** (multi-remote §15; proposed: marker
  together with the switch, band list right after).
- **`restore`** options (non-system restore, confirmation text), see
  [restore-spec.md §8](restore-spec.md#8-open-questions).
- **Finder bridge**: its own open questions (encryption warning, cache size), see
  [finder-bridge-spec.md §10](finder-bridge-spec.md#10-open-questions).
