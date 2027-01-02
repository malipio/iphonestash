# Development and tests

Development tooling is managed with [uv](https://docs.astral.sh/uv/) (`brew install uv`):
`uv run` installs the tool itself, `pytest` and `ruff` into a local `.venv`. `./iphonestash` runs the
code of the clone directly.

**Installing your clone** as the `iphonestash` command:
```
uv tool install --editable .            # the command runs the clone's code: changes apply at once
uv tool install .                       # or a frozen copy of the current code, like users get
uv tool install --force --reinstall .   # refresh that copy after changes
uv tool uninstall iphonestash           # remove (config, Keychain item and backups stay)
```
A frozen copy keeps the version in `ips/__init__.py`, so `iphonestash --version` can't tell two
copies apart until you bump it. Only one `iphonestash` can be on your `PATH`: remove an older
symlink or another install first.

**Releasing:** bump `__version__` in `ips/__init__.py`, commit, then `git tag vX.Y.Z` and
`git push --tags`. The release workflow checks that the tag matches the version and creates the
GitHub release with generated notes.

```
uv run pytest                          # everything (about 5 minutes)
uv run pytest -m "not integration"     # unit tests only (under a second)
uv run pytest -k "names or verify"     # only tests whose names match
uv run ruff check .                    # lint
```

The tests don't touch a real iPhone, Google Drive, your Keychain or your config file:

- **`tests/fake-bin/`** replaces `idevice_id`, `ideviceinfo` and `idevicebackup2`. The fake
  `idevicebackup2` writes realistic synthetic backups made by `tests/make_backup.py`, plain or
  encrypted in Apple's format, and keeps a reference copy to compare against. Wrappers around
  `rclone` and `ditto` can simulate an upload that fails halfway, or a copy that comes out wrong.
- **An rclone `local` remote** in each test's temporary folder stands in for Google Drive.
- **Everything else runs for real:** disk images, encryption, compaction, `fsck_hfs`, mounting,
  syncing, locking and recovery.

After each successful backup, the tests download the image, mount it and compare it
byte-for-byte with what the fake iPhone produced. pytest keeps the temporary folders of its last
three runs, including a log of every command a test ran; a failure shows the folder's path.

| Area | What it covers |
|---|---|
| Unit (54, `tests/test_ips.py`) | Folder names (name + marketing model + UDID, unsafe characters, unknown models, old UDID-only names); config file parsing and priority; rclone exit codes (an unreachable Drive is fatal); locks; clean-up after a failure; battery detection (compaction is skipped on battery); comparing two listings, and errors in the statistics that neither fail a run nor name a file; a partly written line in `stats.jsonl` is removed; AES against the RFC 3394 and FIPS 197 vectors and against `openssl`; comparing MD5 lists; what `verify` records about differing files; a full disk, a lost connection or a short read error isn't reported as a damaged backup |
| Backup (6) | First and incremental backup; phone-side failure (Drive unchanged); interrupted upload + `resume`; `mount` refused while an upload is pending; foreign `.incomplete` marker; Ctrl-C mid-backup (exit 130, unmounted, local copy deleted, Drive unchanged); live and stale locks |
| Statistics (5) | File history equal to the fake iPhone's known changes (new, replaced with the same size, deleted, rewritten in place), streamed and downloaded; totals in `stats.jsonl`; no file ID outside the image; history or totals that can't be written don't fail the backup; runs that fail before the upload leave neither; listing changes no access times |
| Import (2) | Unfinished Finder backup refused; unreadable folder; import under a readable name; Finder backup left unchanged; second import refused; image identical to the Finder backup; next backup continues incrementally and takes the phone's name |
| Verify (9) | Checks before upload; streamed `verify` with password, without, and with a wrong one; each `--depth` runs exactly its parts; unfinished backup **not uploaded**; damaged image detected; a band that differs from its stored MD5 or can't be read; a remote without MD5s; Ctrl-C, low disk, `kill -9`, rclone dying, and a backup changed on Drive during the check; `ISTASH_MODE=download`; `--local`, with file names only in the details file; unknown backup |
| Checker (12) | The content check against damaged backups: wrong password, another iPhone's backup, missing file, truncated file, damaged database inside an encrypted file, damaged `Manifest.db` (plain and encrypted), unfinished backup, missing `Info.plist`; progress output |
| Names (2) | Old UDID-only folder renamed; phone renamed → folder renamed (still one folder); `list` shows names; `mount`/`unmount`/`verify` by part of the name; ambiguous and unknown names; two folders for one iPhone refused |
| Progress (4) | Numbered steps in `import` and `backup`; progress lines while copying; verification result shown; import log written; a copy that differs from the source is caught (nothing uploaded); Ctrl-C while copying (exit 130, no processes left behind, clean-up still logged) |

**Last run (2027-01-02): 98 passed** (54 unit, 44 integration), on AC power, so with compaction. `ruff check` passes.
`hdiutil compact` refuses to run on battery (*Function not implemented*), so on battery the tool
skips compaction and the tests don't exercise it; run them on AC power to cover compaction too.

The checker's decryption was tested against synthetic encrypted backups that follow Apple's
format: a keybag with class keys wrapped by a key derived from the password (PBKDF2-SHA256, then
PBKDF2-SHA1), RFC 3394-wrapped per-file keys, and AES-256-CBC files. The key unwrapping and
decryption (`ips/crypto.py`) are also checked against the official RFC 3394 and FIPS 197 test vectors.

`devices` was checked against a real connected iPhone (iOS 26.6.2). Real streamed backups to Google
Drive were made on 2026-12-20: an old iPhone 5 (1 GB; `verify` passed, without the backup password)
and a 117 GB iPhone (9 GiB of changes, 34 min over USB); details are in the
[streaming spec](design/streaming-spec.md). **Still untested on real data:** the streamed
`verify`, and any `verify` of a large backup with the iPhone backup password
([milestones 1a2–1a3](design/MASTER-PLAN.md)).

## Implementing a milestone
Each milestone of the [master plan](design/MASTER-PLAN.md#milestones) gets its own session, git worktree and pull request.
Do them one after another, each from the updated `main`: nearly all of them change `workflow.py` and `cli.py`.

1. **Spike first, if the spec has open questions that could change the design.** That is its own session; the answers go into the spec.
2. **Start:** `claude --worktree m1a1-stats`, with a prompt such as:
   > Implement milestone 1a1 of docs/design/MASTER-PLAN.md, following "Implementing a milestone" in docs/development.md.
3. **Implement** the spec with its tests. Update the user documentation, and the status in the spec and the master plan. If the spec
   turns out to be wrong or unclear, ask instead of deciding silently.
4. **Check:** `uv run pytest` (all tests, on AC power if compaction is involved) and `uv run ruff check .`.
5. **Review:** `/code-review high --fix`, then step 4 again.
6. **Pull request:** what changed, the test results, and a list of the checks that need a real iPhone, Drive or a password.
   The session never merges.
7. **The user** does those checks with `./iphonestash` from the worktree, then merges. The session must not run commands that change
   real backups on Drive, and never asks for passwords.

No real device names, UDIDs or e-mail addresses in code, documentation, commits or pull requests: the repository is published.
