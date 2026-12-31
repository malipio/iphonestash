# Scheduled backups

**Status:** spec (2026-12-30), needs a spike (T1–T4) · **Component:** new `ips/schedule.py`, `cli.cmd_schedule`,
`backup --due` · **Depends on:** [backup-info-spec.md](backup-info-spec.md)

## 1. Problem
Backups happen only when someone remembers to run them.

## 2. What is possible
**It can't be fully unattended.** The logs show recent iOS waiting for the passcode on the iPhone at the start of each backup
("Waiting for passcode to be entered on the device"), and a locked phone failing with error 208. So the schedule starts
the backup, asks for the passcode at a good moment, and tries again until it worked.

## 3. Goals
- G1. A backup about every two weeks (configurable), over Wi-Fi when possible, USB otherwise.
- G2. When it can't run now (away, locked, Mac asleep, Drive unreachable), it tries again by itself.
- G3. At most one reminder a day per iPhone.

## 4. User experience
```
iphonestash schedule on                     # every 14 days, every iPhone with a backup on Drive
iphonestash schedule on --every 7d alex     # only this one
iphonestash schedule                        # on or off, last and next backup per iPhone, last error
iphonestash schedule off
```
When a backup is due and the iPhone is reachable, a macOS notification says: "iPhone Alex: backup is due. Unlock it and enter the
passcode." A second one reports success or the final error.

## 5. How it works
- `schedule on` writes a per-user LaunchAgent to `~/Library/LaunchAgents/` and loads it; `off` unloads and deletes it. It runs
  `iphonestash backup --due` every hour while the user is logged in. After sleep, launchd starts a missed run on wake.
- The agent needs the absolute path of the program and a `PATH` with Homebrew. `schedule` warns if that program is gone (moved
  or uninstalled).
- Interval and iPhones are stored in the config file (`ISTASH_SCHEDULE_EVERY`, `ISTASH_SCHEDULE_DEVICES`), so the agent file never
  changes with them.
- **`backup --due`**, for each chosen iPhone:
  1. Last backup less than the interval ago: done, silently. The time comes from a local state file, which is refreshed from
     `info.json` at most once a day, so the hourly run doesn't call Drive each time.
  2. Not reachable over USB or Wi-Fi: done, silently. After two missed intervals: one reminder a day.
  3. Pending upload: finish it first; that needs no iPhone.
  4. Otherwise notify, then a normal `backup`: same lock, checks and rules.
  5. Failed: the next hourly run tries again.
- Another run holding the lock isn't an error here.
- Output goes to `<log_dir>/schedule.log`, with nothing for runs that had nothing to do.
- A first backup is never started by the schedule: it needs a full upload and a decision.

## 6. To find out (spike)
| # | Question | If not |
|---|---|---|
| T1 | From launchd: is the Keychain passphrase readable, do `nfsmount` and `hdiutil` work? | document the permission to grant |
| T2 | A locked iPhone over Wi-Fi: is it listed, how long does the passcode prompt wait, what fails first? | adjust the text and retry timing |
| T3 | Does a second attempt within the hour ask for the passcode again? | retry less often after a passcode timeout |
| T4 | Notifications from a command-line tool: which way works without an extra app? | log and `schedule` status only |

## 7. Later: without this Mac
A cloud server can't do it: the iPhone must be paired with, and on the same network as, the machine making the backup. A
small always-on computer at home could, but it needs a replacement for `hdiutil`, which exists only on macOS, unless it is a
Mac. Not planned.

## 8. Tests
- `--due` with a fake clock: not due, due, unreachable, locked, pending upload, busy lock, Drive unreachable; one reminder a day.
- `schedule on/off/status` with the agent folder and `launchctl` replaced by fakes: the tests never load a real agent.
- Real: one complete cycle over Wi-Fi.
