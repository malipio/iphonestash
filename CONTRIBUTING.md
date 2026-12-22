# Contributing

Bug reports and pull requests are welcome.

- The tool supports Python 3.9+ and uses the standard library and macOS system tools. Add a
  runtime dependency only when it's clearly worth it, in `pyproject.toml`. Development tools
  (pytest, ruff) are managed with [uv](https://docs.astral.sh/uv/).
- Run `uv run ruff check .` and `uv run pytest` before sending a change. The integration tests
  need macOS and rclone; they never touch a real iPhone, Drive, the Keychain or your config.
  See [Development and tests](docs/development.md).
- Don't change the on-disk and on-remote formats (config file, Keychain item, staging layout,
  lock folders, log names, remote folder names) without a migration: existing backups depend on
  them.
- Design notes and the roadmap are in [docs/design/](docs/design/MASTER-PLAN.md).
- When you share logs, remove UDIDs, device names and remote paths.
