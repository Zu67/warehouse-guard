# warehouse-guard for VS Code and Cursor

Inline SQL, Python, and dbt guardrails in the editor. The extension shells out to the [`warehouse-guard`](https://pypi.org/project/warehouse-guard/) CLI — the same engine that blocks `DROP`, `TRUNCATE`, unbounded `DELETE`/`UPDATE`, `dbt --full-refresh`, and production writes from Claude Code and Cursor hooks.

Works in **VS Code**, **Cursor**, and other Open VSX-compatible editors.

## Install

1. Install the extension from the [VS Code Marketplace](https://marketplace.visualstudio.com/), [Open VSX](https://open-vsx.org/), or a `.vsix`:
   ```bash
   cursor --install-extension warehouse-guard-0.1.1.vsix
   # or: code --install-extension warehouse-guard-0.1.1.vsix
   ```
2. Install the CLI (required):
   ```bash
   pip install warehouse-guard
   ```
   Inline squiggles use `warehouse-guard scan`, added in **0.1.1**. If the binary is not on `PATH`, set `warehouseGuard.executablePath`.

## What you get

- **Problems panel squiggles** in `.sql`, `.ddl`, `.dml`, dbt Jinja SQL, and `.py` files (SQL / warehouse-CLI string literals)
- Scan on **open** and **save**
- **Status bar** item: `WG` when clean, counts when there are errors or warnings
- Commands to **install Cursor and Claude Code hooks** in the current workspace (`warehouse-guard init --install`)

Open a file such as:

```sql
DROP TABLE prod.orders;
SELECT * FROM prod.orders;
```

WG001 is an error (block). WG006 is a warning (ask). Suggestions appear in the diagnostic message.

## Commands

| Command | What it does |
| --- | --- |
| `warehouse-guard: Scan Active File` | Run `warehouse-guard scan` on the current editor |
| `warehouse-guard: Scan Workspace` | Scan SQL and Python files in the workspace |
| `warehouse-guard: Install Cursor and Claude Code Hooks` | Write/merge `.cursor/hooks.json` and `.claude/settings.json` |
| `warehouse-guard: Show Output Channel` | Debug CLI invocations |
| `warehouse-guard: Configure Executable Path` | Open `warehouseGuard.executablePath` |
| `warehouse-guard: Show Install Instructions` | How to install the CLI |

## Settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `warehouseGuard.executablePath` | `""` | Full path to the CLI; empty uses `PATH` then `python3 -m warehouse_guard` |
| `warehouseGuard.runOnSave` | `true` | Scan when a file is saved |
| `warehouseGuard.runOnOpen` | `true` | Scan when a file is opened |
| `warehouseGuard.enabledFileTypes` | `["sql","python"]` | Languages to scan |
| `warehouseGuard.extraArgs` | `[]` | Extra args appended to `scan` |
| `warehouseGuard.policyPath` | `""` | Optional `warehouse-guard.yaml`; empty searches the workspace |
| `warehouseGuard.enableStatusBar` | `true` | Status bar indicator |
| `warehouseGuard.scanTimeoutMs` | `15000` | CLI timeout |
| `warehouseGuard.excludeGlobs` | node_modules, venv, dbt `target` / `dbt_packages` | Workspace-scan skips |

## Missing CLI

If `warehouse-guard` is not installed, the extension shows a warning with **Configure Path** and **Install Instructions**. It never fails closed by pretending the query is safe: it just does not publish diagnostics until the CLI runs.

## Development

From the repository root:

```bash
python -m pip install -e ".[dev]"
cd vscode-extension
npm install
npm test
npm run compile
npm run package   # writes a .vsix
```

The extension is Open VSX compatible: it uses only the VS Code extension API, bundles to `dist/extension.js`, and ships Apache-2.0 metadata in `package.json`.
