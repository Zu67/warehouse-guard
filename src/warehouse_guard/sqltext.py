"""SQL text helpers that stay dialect-aware without executing anything."""

from __future__ import annotations

import re

from warehouse_guard.jinja import contains_jinja, mask_jinja_variants

SQL_START_RE = re.compile(
    r"""
    ^\s*
    (?:
        (?:--[^\n]*\n) |
        (?:/\*.*?\*/) |
        \s
    )*
    (WITH|SELECT|INSERT|UPDATE|DELETE|DROP|TRUNCATE|CREATE|ALTER|MERGE|
     COPY|GRANT|REVOKE|CALL|USE|BEGIN|COMMIT|ROLLBACK|REPLACE|EXECUTE|
     COMMENT|DESCRIBE|DESC|SHOW|EXPLAIN|UNDROP|CLONE)\b
    """,
    re.IGNORECASE | re.DOTALL | re.VERBOSE,
)

WAREHOUSE_HINT_RE = re.compile(
    r"\b(dbt|snowsql|snow|databricks|psql|spark-sql|spark_sql|duckdb|bq)\b",
    re.IGNORECASE,
)


def looks_like_sql(text: str) -> bool:
    if not text or not text.strip():
        return False
    candidates = mask_jinja_variants(text) if contains_jinja(text) else (text,)
    return any(SQL_START_RE.search(candidate) is not None for candidate in candidates)


def strip_sql_comments(sql: str) -> str:
    """Remove SQL comments while preserving string and quoted-identifier contents."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch in {"'", '"', "`"}:
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                out.append(sql[i])
                if sql[i] == quote:
                    if quote == "'" and i + 1 < n and sql[i + 1] == "'":
                        out.append(sql[i + 1])
                        i += 2
                        continue
                    i += 1
                    break
                if sql[i] == "\\" and i + 1 < n:
                    out.append(sql[i + 1])
                    i += 2
                    continue
                i += 1
            continue
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def normalize_ident(value: str | None) -> str:
    if not value:
        return ""
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'", "`"}:
        text = text[1:-1]
    return text.replace('""', '"').lower()
