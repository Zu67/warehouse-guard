# warehouse-guard

[![CI](https://github.com/Zu67/warehouse-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/Zu67/warehouse-guard/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/warehouse-guard.svg)](https://pypi.org/project/warehouse-guard/)
[![Python versions](https://img.shields.io/pypi/pyversions/warehouse-guard.svg)](https://pypi.org/project/warehouse-guard/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

Hook-enforced guardrails for Claude Code and Cursor working on Databricks, Snowflake, and dbt.

`CLAUDE.md` and rules files are polite suggestions. `warehouse-guard` is a deterministic `PreToolUse` hook: it parses SQL and CLI commands with [sqlglot](https://github.com/tobymao/sqlglot), then **allows**, **asks**, or **blocks** before the agent can drop, truncate, full-refresh, or mutate production data.

No warehouse credentials. No hosted service. A local CLI and hook.

## The failure mode

A platform lead rolls coding agents out to a data engineering team. The repo has a careful `CLAUDE.md`:

> Never run `DROP`, `TRUNCATE`, or `dbt run --full-refresh` against prod.

The agent still does this:

```bash
snow sql -q "DELETE FROM prod.analytics.orders"
dbt build --full-refresh --target prod
```

Rules files cannot stop a tool call. A `PreToolUse` hook can.

## Before / after

**Before.** The agent shells out, the warehouse accepts the statement, and the damage is done.

```text
Agent:  databricks sql -e "DROP TABLE analytics_prod.marts.fct_orders"
Hook:   (none)
Result: table gone
```

**After.** `warehouse-guard check` reads the hook payload, parses the SQL, and denies the call.

```text
Agent:  databricks sql -e "DROP TABLE analytics_prod.marts.fct_orders"
Hook:   WG001 block
        DROP TABLE targets protected production objects: analytics_prod.marts.fct_orders.
        Suggested alternative: Clone or snapshot the object first, and run destructive DDL
        only in a non-prod catalog after review.
Result: tool call never runs
```

Safe work still flows:

```bash
warehouse-guard check --sql "SELECT id FROM prod.orders LIMIT 25"
# No warehouse-guard rules matched.

warehouse-guard check --command "dbt run --target dev"
# No warehouse-guard rules matched.
```

Commented-out danger is ignored because the engine walks a sqlglot AST, not a regex over the raw string:

```sql
-- DROP TABLE prod.orders
SELECT id FROM prod.orders LIMIT 10
```

![warehouse-guard blocking a production dbt full-refresh and a DROP TABLE in milliseconds](https://raw.githubusercontent.com/Zu67/warehouse-guard/main/docs/demo.svg)

## 60-second quickstart

```bash
pip install warehouse-guard
# or: uvx warehouse-guard eval

warehouse-guard eval
warehouse-guard init --install
```

`eval` runs the bundled fixture suite with zero credentials and prints catch rate and false-positive rate. `init --install` writes `warehouse-guard.yaml` and merges hooks into:

- Claude Code: `.claude/settings.json`
- Cursor: `.cursor/hooks.json`

Then put `warehouse-guard` on `PATH` for the agent session (`pip install warehouse-guard` or `uvx warehouse-guard check`).

Try the engine without an agent:

```bash
warehouse-guard check --sql "TRUNCATE TABLE prod.orders"
warehouse-guard check --command "dbt run --full-refresh"
warehouse-guard check --command "dbt run --target prod"
warehouse-guard scan models/orders.sql          # JSON diagnostics with line/column spans
```

Exit codes for `--sql` / `--command` / `scan`: `0` allow, `10` ask, `20` block.

## What it catches

| Rule | ID | Default | What it stops |
| --- | --- | --- | --- |
| `drop_truncate` | WG001 | block | `DROP` / `TRUNCATE`, including protected catalogs and schemas |
| `unbounded_delete_update` | WG002 | block | `DELETE` / `UPDATE` with no `WHERE`, or a tautology such as `WHERE 1=1` |
| `dbt_full_refresh` | WG003 | block | `dbt run` / `dbt build` with `--full-refresh` |
| `dbt_protected_target` | WG004 | ask | dbt writes with `--target prod` (or any configured protected target) |
| `protected_write` | WG005 | block | `INSERT`, `MERGE`, `CREATE OR REPLACE`, `ALTER`, `COPY INTO`, and bounded `UPDATE`/`DELETE` on protected objects |
| `unbounded_select_star` | WG006 | ask | `SELECT *` without `LIMIT` on protected or configured large tables |
| `unparsed_sql` | WG007 | ask | Warehouse SQL that sqlglot cannot parse (fail closed) |

The extractor understands:

- raw SQL, including CTEs, subqueries, multi-statement scripts, mixed-case keywords, and comments inside statements (`/* safe */ TrUnCaTe /* oops */ TABLE …`)
- dbt Jinja (`{{ config(...) }}`, `{% if is_incremental() %}`, `{{ ref() }}`, `{{ source() }}`, `{{ this }}`) so a model file cannot hide `DROP` / `TRUNCATE`
- `dbt run|build|seed|snapshot`, `--full-refresh` / `-f`, `--target` / `-t`, and `DBT_TARGET=`
- `snow sql`, `snowsql`, `databricks sql`, `psql`, `spark-sql`, including quoted and multiline `-q` / `-e` / `--query` / `--execute`
- `python -c` strings, `python -m dbt`, `uv run dbt`, `poetry run dbt`, `bash -lc`
- Claude Code and Cursor hook payloads, including `Write` / `Edit` of `.sql` files

Safe `SELECT` queries that only mention the words `drop`, `truncate`, or `delete` in column names or string literals (`WHERE status = 'deleted'`, `SELECT drop_off_date`) are allowed. The engine walks a sqlglot AST, not a regex over the raw string.

## Policy

`warehouse-guard.yaml`:

```yaml
version: 1
mode: enforce          # enforce | dry-run
audit_log: .warehouse-guard/audit.jsonl

protected:
  catalogs: [prod, analytics_prod]
  schemas: [prod, analytics_prod]
  dbt_targets: [prod, production]
  large_tables: [analytics_prod.marts.fct_orders]

rules:
  drop_truncate: block
  unbounded_delete_update: block
  dbt_full_refresh: block
  dbt_protected_target: ask
  protected_write: block
  unbounded_select_star: ask
```

Each rule is `block`, `ask`, or `allow`. `mode: dry-run` writes the would-be verdict to the audit log and lets the tool call proceed.

Every `check` appends a JSONL record with the decision, rule IDs, and source text.

## Hook protocols

`warehouse-guard check` auto-detects the payload on stdin.

**Claude Code `PreToolUse`** returns:

```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "WG001: DROP TABLE targets protected production objects: prod.orders. ..."
  }
}
```

`ask` maps to Claude Code's `"ask"` confirmation prompt.

**Cursor `beforeShellExecution`** returns `{ "permission": "allow" | "deny" | "ask", ... }`.

**Cursor `preToolUse`** currently accepts `"ask"` in the schema but does not enforce it, so warehouse-guard fails closed and returns `"deny"` for ask verdicts on that event. Install the `beforeShellExecution` hook if you want a real confirmation prompt for shell commands.

## 60-second eval

```bash
warehouse-guard eval
```

The suite covers dangerous and safe SQL/dbt/CLI, plus edge cases: commented-out `DROP`, mixed-case `TRUNCATE` with block comments, multi-statement scripts, `DROP` inside a string literal, fake Jinja delimiters inside strings/comments, `config(pre_hook=...)` / `run_query(...)` DDL, CTEs and subqueries with unbounded `DELETE`/`UPDATE`/`MERGE`, tautological `MERGE ON TRUE`, dbt Jinja wrappers, `dbt build -t production -f`, quoted/multiline warehouse CLIs, `python -c`, `WHERE status = 'deleted'`, `SELECT drop_off_date`, `dbt test --target prod`, `echo dbt run --full-refresh`, and dev vs prod targets.

Example output:

```text
warehouse-guard eval
cases: 115
dangerous: 77  caught: 77  catch rate: 100.0%
safe: 38  false positives: 0  false-positive rate: 0.0%
exact matches: 115/115  (100.0%)
elapsed: 0.06s
result: pass
```

## Architecture

```text
hook stdin / --sql / --command / scan FILE
            │
            ▼
     extract.py          shell split, dbt --full-refresh/-f, CLI -q/-c/-e, Python strings
            │
            ▼
     jinja.py            mask {{ config/ref/this }} and {% if %} so sqlglot sees SQL
            │
            ▼
     parse_sql.py        sqlglot, dialects: snowflake, databricks, spark, postgres
            │
            ▼
     analyze.py          AST walk: Drop, Truncate, Delete/Update/MERGE, writes, SELECT *
            │
            ▼
     engine.py           policy severity → allow | ask | block
            │
            ├── hooks.py     Claude Code / Cursor protocol JSON
            └── audit.py     .warehouse-guard/audit.jsonl
```

sqlglot is the source of truth for SQL. Jinja is masked, not executed. Regex is used only to find candidate commands and to fail closed on unparsed warehouse statements.

## VS Code / Cursor extension

Inline warnings and errors in `.sql`, `.py`, and dbt SQL files, plus a status bar item and commands to install Cursor / Claude Code hooks.

The editor never reimplements the rules. It runs `warehouse-guard scan` (JSON diagnostics with line/column spans) from the same CLI you already use as a hook.

```bash
pip install warehouse-guard          # 0.1.1+ for `scan`
cd vscode-extension && npm install && npm run package
cursor --install-extension warehouse-guard-0.1.0.vsix
```

Install from the VS Code Marketplace or Open VSX once published, or sideload the `.vsix`. If the CLI is not on `PATH`, set `warehouseGuard.executablePath`. Details, settings, and commands: [`vscode-extension/README.md`](vscode-extension/README.md).

`warehouse-guard scan models/orders.sql` prints the same JSON the extension consumes:

```bash
warehouse-guard scan --stdin --filename job.py --format json < job.py
```

Exit codes match `check`: `0` allow, `10` ask, `20` block.

## Development

```bash
git clone https://github.com/Zu67/warehouse-guard.git
cd warehouse-guard
python -m pip install -e ".[dev]"
ruff check src tests
pytest
warehouse-guard eval

cd vscode-extension
npm install
npm test
npm run package
```

## License

Apache-2.0
