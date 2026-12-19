"""Parse SQL with sqlglot, trying warehouse dialects in policy order."""

from __future__ import annotations

import logging

from sqlglot import exp, parse
from sqlglot.errors import ErrorLevel, ParseError, TokenError

from warehouse_guard.jinja import contains_jinja, mask_jinja_variants
from warehouse_guard.sqltext import looks_like_sql

logging.getLogger("sqlglot").setLevel(logging.ERROR)


def _score(statements: list[exp.Expression | None]) -> tuple[int, int]:
    real = [stmt for stmt in statements if stmt is not None]
    commands = sum(1 for stmt in real if isinstance(stmt, exp.Command))
    return (len(real) - commands, -commands)


def _parse_one(
    sql: str,
    dialects: list[str],
    dialect_hint: str | None,
) -> list[exp.Expression]:
    candidates: list[str | None] = []
    if dialect_hint:
        candidates.append(dialect_hint)
    for dialect in dialects:
        if dialect not in candidates:
            candidates.append(dialect)
    candidates.append(None)

    best: list[exp.Expression] | None = None
    best_score = (-1, 0)
    last_error: Exception | None = None

    for dialect in candidates:
        try:
            parsed = parse(sql, dialect=dialect, error_level=ErrorLevel.IGNORE)
        except (ParseError, TokenError) as exc:
            last_error = exc
            continue
        statements = [stmt for stmt in parsed if stmt is not None]
        if not statements:
            continue
        score = _score(statements)
        if score > best_score:
            best = statements
            best_score = score
            if score[0] > 0 and score[1] == 0:
                break

    if best is not None:
        return best
    if last_error is not None:
        raise ParseError(str(last_error)) from last_error
    return []


def parse_sql(
    sql: str,
    dialects: list[str],
    dialect_hint: str | None = None,
) -> list[exp.Expression]:
    texts = mask_jinja_variants(sql) if contains_jinja(sql) else [sql]
    combined: list[exp.Expression] = []
    last_error: Exception | None = None
    for text in texts:
        try:
            statements = _parse_one(text, dialects, dialect_hint)
        except ParseError as exc:
            last_error = exc
            continue
        combined.extend(statements)

    if combined:
        return combined
    if last_error is not None:
        raise ParseError(str(last_error)) from last_error
    if any(looks_like_sql(text) for text in texts):
        raise ParseError("sqlglot returned no statements")
    return []
