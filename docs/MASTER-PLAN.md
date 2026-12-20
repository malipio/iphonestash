# Master plan

Index of all specs for `iphone-gdrive-backup`, the decisions taken so far, and the order of work.

## Specs
| Spec | Status | Depends on | Summary |
|---|---|---|---|
| [python-port-spec.md](python-port-spec.md) | **done**: the `.sh` was retired on 2026-12-20 | n/a | Python rewrite with the same commands, settings, Keychain item, staging, locks and remote layout as the old `.sh`; now the only implementation |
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
| 2026-12-20 | **Python tooling for development**: uv, pytest, ruff (`pyproject.toml`, dev dependencies only); the bash test runner and fake tools rewritten in Python | No shell scripts left; the tool itself stays standard-library only |

## Milestones
| # | Milestone | Spec | Done when |
|---|---|---|---|
| 1 | Real-world check of the Python version | python-port §7 | `list`, `verify` and one `backup` against the real remote succeed (backups made by the old `.sh` continue incrementally) |
| 2 | Choose the tool name | n/a | Name decided; the config path and Keychain item stay the same (or are migrated) |
| 3 | ~~Retire the `.sh`~~ **done 2026-12-20** | python-port §7 | `.sh` and `backup_check.py` deleted; tests ported to pytest |
| 4 | Multi-remote spike | multi-remote §13 | R1–R6 answered on the real NAS |
| 5 | Remote switch + target marker | multi-remote §5–6a | `remotes` tests pass; existing tests unchanged |
| 6 | Band list | multi-remote §7 | integrity tests pass; `verify` checks sha256 |
| 7 | SMB/NFS documentation | multi-remote §8 | README section; one real NAS backup verified |
| 8 | Re-base the Finder bridge | finder-bridge | spec updated to Python + several remotes, then implemented |
| 9 | (optional) Spanning | multi-remote §12 | union spike passed; free-space check per upstream |

Milestone 2 comes before 5 because the multi-remote work rewrites about 40 user-facing messages
("Google Drive" → the remote's name). Doing it after the rename avoids doing it twice. (Milestone 3
was done first, so there is no `.sh` left to ignore `--remote`/`IDB_REMOTES`.)

## Open decisions
- **Tool name**: no longer Drive-only (multi-remote §15).
- **`remove NAME@remote`**: a command to delete old copies (multi-remote §15).
- **Ship order of the target marker and the band list** (multi-remote §15; proposed: marker
  together with the switch, band list right after).
- **Finder bridge**: its own open questions (encryption warning, cache size), see
  [finder-bridge-spec.md §10](finder-bridge-spec.md#10-open-questions).
