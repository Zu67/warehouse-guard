# Changelog

## 0.1.0

- Initial VS Code / Cursor (Open VSX) extension
- Runs `warehouse-guard scan` on SQL, Python, and dbt SQL files, including f-string SQL
- Nested `warehouse-guard.yaml` policies are discovered from the file's directory
- In-flight scans are cancelled on newer edits, file close, and deactivate
- Status bar, output channel, and commands to install Cursor / Claude Code hooks
- Falls back to `warehouse-guard check --format json` for SQL when `scan` is unavailable
