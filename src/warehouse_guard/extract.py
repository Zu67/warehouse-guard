"""Extract warehouse commands and SQL snippets from shell, Python, and hook payloads."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from warehouse_guard.sqltext import WAREHOUSE_HINT_RE, looks_like_sql

SQL_FILE_SUFFIXES = {".sql", ".ddl", ".dml"}
MAX_SQL_FILE_BYTES = 1_000_000

DBT_WRITE_COMMANDS = {"run", "build", "seed", "snapshot", "run-operation"}
WAREHOUSE_CLIS = {
    "dbt",
    "snow",
    "snowsql",
    "databricks",
    "psql",
    "spark-sql",
    "spark_sql",
    "duckdb",
    "bq",
    "clickhouse",
    "clickhouse-client",
    "trino",
    "presto",
}
PYTHON_BINS = {"python", "python3", "python3.10", "python3.11", "python3.12", "python3.13"}
SHELL_BINS = {"bash", "sh", "zsh", "dash"}
WRAPPERS = {"command", "sudo", "env", "time", "nice", "nohup", "stdbuf", "uv", "poetry", "pipenv"}

SQL_FLAGS = {
    "-q",
    "-c",
    "-e",
    "--query",
    "--command",
    "--execute",
    "-Q",
    "--sql",
    "--statement",
}
FILE_FLAGS = {"-f", "--file", "--filename"}


@dataclass
class ExtractedSQL:
    sql: str
    origin: str
    dialect_hint: str | None = None


@dataclass
class DbtInvocation:
    argv: list[str]
    subcommand: str | None
    full_refresh: bool
    target: str | None
    raw: str


@dataclass
class Extraction:
    raw: str
    sql_snippets: list[ExtractedSQL] = field(default_factory=list)
    dbt_invocations: list[DbtInvocation] = field(default_factory=list)
    warehouse_commands: list[str] = field(default_factory=list)
    unread_sql_files: list[str] = field(default_factory=list)


def split_compound_commands(command: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(command):
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(command):
                buf.append(command[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in {"'", '"'}:
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if command.startswith("&&", i) or command.startswith("||", i):
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
            i += 2
            continue
        if ch in {";", "|", "\n"}:
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    piece = "".join(buf).strip()
    if piece:
        parts.append(piece)
    return parts


def _tokenize(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def _basename(token: str) -> str:
    return Path(token).name.lower()


def _consume_env_and_wrappers(argv: list[str]) -> tuple[dict[str, str], list[str]]:
    env: dict[str, str] = {}
    i = 0
    while i < len(argv):
        token = argv[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", token):
            key, value = token.split("=", 1)
            env[key] = value
            i += 1
            continue
        name = _basename(token)
        if name in WRAPPERS:
            i += 1
            if name == "env":
                while i < len(argv) and (
                    argv[i].startswith("-")
                    or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[i])
                ):
                    if "=" in argv[i] and not argv[i].startswith("-"):
                        key, value = argv[i].split("=", 1)
                        env[key] = value
                    i += 1
            elif name in {"uv", "poetry", "pipenv"}:
                if i < len(argv) and argv[i] == "run":
                    i += 1
            elif name == "sudo":
                while i < len(argv) and argv[i].startswith("-"):
                    i += 1
            continue
        break
    return env, argv[i:]


def _flag_value(argv: list[str], names: set[str]) -> list[str]:
    values: list[str] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token in names and i + 1 < len(argv):
            values.append(argv[i + 1])
            i += 2
            continue
        for name in names:
            prefix = name + "="
            if token.startswith(prefix):
                values.append(token[len(prefix) :])
                break
        i += 1
    return values


# dbt flags that consume the following token as a value. ``-f`` / ``-x`` are
# booleans and must not steal the next argument (or be stolen as a value).
DBT_VALUE_FLAGS = {
    "-t",
    "--target",
    "--project-dir",
    "--profiles-dir",
    "-s",
    "--select",
    "--exclude",
    "--vars",
    "--profile",
    "--selector",
    "-m",
    "--models",
    "--threads",
    "--state",
    "--defer-state",
    "--indirect-selection",
    "--event-buffer-size",
    "--log-path",
    "--target-path",
}


def _dbt_tokens_skipping_flag_values(argv: list[str]):
    """Yield argv tokens that are not values of dbt flags that take an argument."""
    skip_next = False
    for token in argv:
        if skip_next:
            skip_next = False
            continue
        if token in DBT_VALUE_FLAGS:
            skip_next = True
            yield token
            continue
        if any(token.startswith(name + "=") for name in DBT_VALUE_FLAGS if name.startswith("--")):
            continue
        yield token


def _dbt_target(argv: list[str], env: dict[str, str]) -> str | None:
    values = _flag_value(argv, {"-t", "--target"})
    if values:
        return values[-1]
    for key in ("DBT_TARGET", "DBT_PROFILES_TARGET"):
        if env.get(key):
            return env[key]
    return None


def _dbt_full_refresh(argv: list[str]) -> bool:
    """dbt's ``-f`` is the short form of ``--full-refresh`` (not a SQL file flag).

    Values of ``-s`` / ``--select`` / ``--exclude`` / ``--vars`` (including
    ``dbt run -s -f``) are not treated as the full-refresh flag.
    """
    for token in _dbt_tokens_skipping_flag_values(argv):
        if token in {"--full-refresh", "-f"}:
            return True
        if token.startswith("--full-refresh="):
            value = token.split("=", 1)[1].strip().lower()
            if value not in {"0", "false", "no", "off"}:
                return True
    return False


def _dbt_subcommand(argv: list[str]) -> str | None:
    skip_next = False
    for token in argv[1:]:
        if skip_next:
            skip_next = False
            continue
        if token in DBT_VALUE_FLAGS:
            skip_next = True
            continue
        if token.startswith("-"):
            continue
        return token
    return None


def _read_sql_file(path_text: str, cwd: Path | None) -> str | None:
    path = Path(path_text)
    if not path.is_absolute() and cwd is not None:
        path = cwd / path
    try:
        if not path.is_file():
            return None
        if path.stat().st_size > MAX_SQL_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def extract_python_sql_strings(code: str) -> list[str]:
    snippets: list[str] = []
    i = 0
    n = len(code)
    while i < n:
        ch = code[i]
        if ch in {"'", '"'}:
            quote = ch
            triple = code[i : i + 3] == quote * 3
            i += 3 if triple else 1
            buf: list[str] = []
            end = quote * 3 if triple else quote
            while i < n:
                if triple and code.startswith(end, i):
                    i += 3
                    break
                if not triple and code[i] == quote:
                    i += 1
                    break
                if code[i] == "\\" and i + 1 < n:
                    buf.append(code[i + 1])
                    i += 2
                    continue
                buf.append(code[i])
                i += 1
            text = "".join(buf)
            if looks_like_sql(text):
                snippets.append(text)
            continue
        i += 1
    return snippets


def _dialect_for_cli(name: str) -> str | None:
    if name in {"snow", "snowsql"}:
        return "snowflake"
    if name == "databricks":
        return "databricks"
    if name in {"psql"}:
        return "postgres"
    if name in {"spark-sql", "spark_sql"}:
        return "spark"
    return None


def extract_from_argv(
    argv: list[str],
    env: dict[str, str],
    raw: str,
    cwd: Path | None,
    extraction: Extraction,
) -> None:
    if not argv:
        return
    name = _basename(argv[0])

    if name in PYTHON_BINS:
        if "-c" in argv:
            idx = argv.index("-c")
            if idx + 1 < len(argv):
                for snippet in extract_python_sql_strings(argv[idx + 1]):
                    extraction.sql_snippets.append(
                        ExtractedSQL(sql=snippet, origin=f"{name} -c", dialect_hint=None)
                    )
        if "-m" in argv:
            idx = argv.index("-m")
            if idx + 1 < len(argv) and argv[idx + 1] == "dbt":
                extract_from_argv(["dbt", *argv[idx + 2 :]], env, raw, cwd, extraction)
        return

    if name in SHELL_BINS:
        for flag in ("-c", "-lc", "-ic"):
            if flag in argv:
                idx = argv.index(flag)
                if idx + 1 < len(argv):
                    nested = extract_from_text(argv[idx + 1], cwd=cwd)
                    extraction.sql_snippets.extend(nested.sql_snippets)
                    extraction.dbt_invocations.extend(nested.dbt_invocations)
                    extraction.warehouse_commands.extend(nested.warehouse_commands)
                    extraction.unread_sql_files.extend(nested.unread_sql_files)
        return

    if name == "dbt" or (name == "dbt.exe"):
        extraction.warehouse_commands.append(raw)
        extraction.dbt_invocations.append(
            DbtInvocation(
                argv=argv,
                subcommand=_dbt_subcommand(argv),
                full_refresh=_dbt_full_refresh(argv),
                target=_dbt_target(argv, env),
                raw=raw,
            )
        )
        return

    if name in WAREHOUSE_CLIS or WAREHOUSE_HINT_RE.search(name):
        extraction.warehouse_commands.append(raw)
        dialect = _dialect_for_cli(name)
        for sql in _flag_value(argv, SQL_FLAGS):
            extraction.sql_snippets.append(
                ExtractedSQL(sql=sql, origin=f"{name} query flag", dialect_hint=dialect)
            )
        for file_flag in _flag_value(argv, FILE_FLAGS):
            contents = _read_sql_file(file_flag, cwd)
            if contents is None:
                extraction.unread_sql_files.append(file_flag)
            else:
                extraction.sql_snippets.append(
                    ExtractedSQL(sql=contents, origin=f"{name} file {file_flag}", dialect_hint=dialect)
                )
        # snow sql "SELECT ..." positional query, databricks leftover SQL strings
        for token in argv[1:]:
            if looks_like_sql(token):
                extraction.sql_snippets.append(
                    ExtractedSQL(sql=token, origin=f"{name} argument", dialect_hint=dialect)
                )
        return

    if looks_like_sql(raw):
        extraction.sql_snippets.append(ExtractedSQL(sql=raw, origin="shell sql", dialect_hint=None))


def extract_from_text(text: str, cwd: Path | None = None) -> Extraction:
    extraction = Extraction(raw=text)
    stripped = text.strip()
    if not stripped:
        return extraction

    if looks_like_sql(stripped) and not _looks_like_shell_invocation(stripped):
        extraction.sql_snippets.append(
            ExtractedSQL(sql=stripped, origin="sql", dialect_hint=None)
        )
        return extraction

    for segment in split_compound_commands(stripped):
        argv = _tokenize(segment)
        env, argv = _consume_env_and_wrappers(argv)
        extract_from_argv(argv, env, segment, cwd, extraction)
        if looks_like_sql(segment) and not extraction.sql_snippets:
            extraction.sql_snippets.append(
                ExtractedSQL(sql=segment, origin="segment sql", dialect_hint=None)
            )
    return extraction


def _looks_like_shell_invocation(text: str) -> bool:
    first = text.strip().split(None, 1)[0] if text.strip() else ""
    name = _basename(first)
    return name in WAREHOUSE_CLIS | PYTHON_BINS | SHELL_BINS | WRAPPERS | {"dbt"}


def _walk_strings(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        found.append(value)
        stripped = value.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                found.extend(_walk_strings(json.loads(stripped)))
            except json.JSONDecodeError:
                pass
        return found
    if isinstance(value, dict):
        for item in value.values():
            found.extend(_walk_strings(item))
        return found
    if isinstance(value, list):
        for item in value:
            found.extend(_walk_strings(item))
    return found


HOOK_TEXT_KEYS = (
    "command",
    "contents",
    "content",
    "new_string",
    "query",
    "sql",
    "statement",
    "code",
    "text",
    "input",
)


def extract_from_hook_payload(payload: dict[str, Any], cwd: Path | None = None) -> Extraction:
    extraction = Extraction(raw=json.dumps(payload, default=str))
    working = cwd
    if working is None:
        cwd_value = payload.get("cwd") or (payload.get("tool_input") or {}).get("working_directory")
        if isinstance(cwd_value, str) and cwd_value:
            working = Path(cwd_value)

    texts: list[str] = []
    if isinstance(payload.get("command"), str):
        texts.append(payload["command"])

    tool_input = payload.get("tool_input")
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except json.JSONDecodeError:
            texts.append(tool_input)
            tool_input = None
    if isinstance(tool_input, dict):
        for key in HOOK_TEXT_KEYS:
            value = tool_input.get(key)
            if isinstance(value, str) and value.strip():
                texts.append(value)
        file_path = tool_input.get("file_path") or tool_input.get("path")
        if isinstance(file_path, str) and Path(file_path).suffix.lower() in SQL_FILE_SUFFIXES:
            for key in ("contents", "content", "new_string"):
                value = tool_input.get(key)
                if isinstance(value, str):
                    texts.append(value)

    # MCP-style payloads sometimes nest the useful text deeper.
    if not texts:
        for candidate in _walk_strings(payload.get("tool_input", payload)):
            if looks_like_sql(candidate) or WAREHOUSE_HINT_RE.search(candidate):
                texts.append(candidate)

    seen: set[str] = set()
    for text in texts:
        if text in seen:
            continue
        seen.add(text)
        nested = extract_from_text(text, cwd=working)
        extraction.sql_snippets.extend(nested.sql_snippets)
        extraction.dbt_invocations.extend(nested.dbt_invocations)
        extraction.warehouse_commands.extend(nested.warehouse_commands)
        extraction.unread_sql_files.extend(nested.unread_sql_files)
        if looks_like_sql(text) and not nested.sql_snippets:
            extraction.sql_snippets.append(
                ExtractedSQL(sql=text, origin="hook text", dialect_hint=None)
            )
    return extraction
