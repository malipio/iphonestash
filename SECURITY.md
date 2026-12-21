# Security

## Reporting a problem

Please report security problems privately, through **Report a vulnerability** on this
repository's *Security* tab, not in a public issue. Include the macOS, rclone and
iphonestash versions, and remove UDIDs, device names and remote paths from any logs.

## What iphonestash protects, and how

- **Backups at rest** are AES-256 encrypted sparse-bundle disk images. The remote (e.g. Google
  Drive) only ever sees encrypted 64 MB bands and the folder name, which contains the device
  name, model and UDID.
- **The image passphrase** is stored in your login Keychain (item `iphone-gdrive-backup` /
  `image-passphrase`). It is passed to `hdiutil` through stdin, never on a command line, and is
  removed from the environment of every child process. `ISTASH_PASSPHRASE` is read only from the
  environment, never from the config file.
- **The iPhone backup password** (Finder's *Encrypt local backup*) is separate: it is used only
  by `verify` to decrypt and check a backup's contents, and is never stored.
- **During a run** the decrypted image is attached locally and the changed bands sit in a local
  cache; both are deleted when the run ends.

Losing the image passphrase means losing the backups: there is no recovery.
