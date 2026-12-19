"""Mask dbt/Jinja so sqlglot can see the SQL underneath.

This does not execute Jinja. Tags become spaces or SQL-safe identifiers so
``{{ config(...) }} DROP TABLE prod.orders`` still parses as DROP, while
``SELECT id FROM {{ ref('orders') }}`` stays a harmless SELECT.

Scanning skips SQL string literals (including dollar-quotes) and ``--`` /
``/* */`` comments, so fake delimiters like ``SELECT '{{'`` cannot swallow a
following ``DROP TABLE``. SQL strings *inside* real Jinja tags
(``config(pre_hook=...)``, ``run_query(...)``) are lifted out so destructive
DDL in hooks and macros is still visible to the analyzer.
"""

from __future__ import annotations

import re

_DIRECTIVE_EXPR = frozenset({"config", "exceptions", "return", "log", "do"})
_TAG_WORD = re.compile(r"[A-Za-z_]\w*")
_STRING_ARG = re.compile(r"""['"]([A-Za-z_][\w]*)['"]""")
_IDENT_SAFE = re.compile(r"[^A-Za-z0-9_]+")
_DOLLAR_TAG = re.compile(r"\$[A-Za-z_][\w]*\$|\$\$")
_SQLISH_RE = re.compile(
    r"\b(WITH|SELECT|INSERT|UPDATE|DELETE|DROP|TRUNCATE|CREATE|ALTER|MERGE|"
    r"COPY|GRANT|REVOKE|CALL|REPLACE|EXECUTE)\b",
    re.IGNORECASE,
)


def contains_jinja(text: str) -> bool:
    return "{{" in text or "{%" in text or "{#" in text


def mask_jinja(text: str, *, backslash_escapes: bool = True) -> str:
    """Replace Jinja tags with SQL-safe placeholders. Newlines are preserved.

    ``backslash_escapes=True`` treats ``\\'`` as an escaped quote (Snowflake,
    MySQL, Spark). ``False`` follows standard SQL (Postgres, DuckDB): a quote
    ends the literal even when preceded by a backslash, and only ``''`` escapes.
    """
    if not contains_jinja(text):
        return text
    spans = _scan(text, backslash_escapes=backslash_escapes)
    if not spans:
        return text
    out: list[str] = []
    cursor = 0
    for start, end, kind, body in spans:
        out.append(text[cursor:start])
        out.append(_replacement(kind, body, text[start:end]))
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def mask_jinja_variants(text: str) -> list[str]:
    """Masked SQL under both quote-escape conventions, deduplicated.

    Warehouse dialects disagree on ``\\'``. Analyzing every variant means a
    fake Jinja delimiter that only lines up under one convention cannot hide
    a ``DROP`` that is real under the other.
    """
    if not contains_jinja(text):
        return [text]
    variants: list[str] = []
    for backslash_escapes in (False, True):
        masked = mask_jinja(text, backslash_escapes=backslash_escapes)
        if masked not in variants:
            variants.append(masked)
    return variants


def _skip_sql_string(text: str, start: int, *, backslash_escapes: bool) -> int:
    """Return the index after a SQL quoted literal starting at ``start``."""
    quote = text[start]
    n = len(text)
    i = start + 1
    while i < n:
        ch = text[i]
        if backslash_escapes and ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == quote:
            if i + 1 < n and text[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _skip_dollar_quote(text: str, start: int) -> int | None:
    match = _DOLLAR_TAG.match(text, start)
    if match is None:
        return None
    tag = match.group(0)
    end = text.find(tag, match.end())
    if end == -1:
        return len(text)
    return end + len(tag)


def _scan(text: str, *, backslash_escapes: bool) -> list[tuple[int, int, str, str]]:
    """Find Jinja tags that appear in SQL text, not inside SQL strings/comments."""
    spans: list[tuple[int, int, str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue
        if ch == "$":
            skipped = _skip_dollar_quote(text, i)
            if skipped is not None:
                i = skipped
                continue
        if ch in {"'", '"', "`"}:
            i = _skip_sql_string(text, i, backslash_escapes=backslash_escapes)
            continue
        if ch != "{":
            i += 1
            continue
        if text.startswith("{{", i):
            kind, closer = "expression", "}"
        elif text.startswith("{%", i):
            kind, closer = "statement", "%"
        elif text.startswith("{#", i):
            kind, closer = "comment", "#"
        else:
            i += 1
            continue
        end = _find_tag_end(text, i, closer)
        if end is None:
            i += 1
            continue
        spans.append((i, end, kind, text[i:end]))
        i = end
    return spans


def _find_tag_end(text: str, start: int, close_inner: str) -> int | None:
    """Exclusive end of a Jinja tag, respecting quotes *inside* the tag."""
    if text.startswith(("{#-", "{%-", "{{-"), start):
        i = start + 3
    else:
        i = start + 2
    quote: str | None = None
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in {'"', "'"}:
            quote = ch
            i += 1
            continue
        if ch == "-" and i + 2 < n and text[i + 1] == close_inner and text[i + 2] == "}":
            return i + 3
        if ch == close_inner and i + 1 < n and text[i + 1] == "}":
            return i + 2
        i += 1
    return None


def _iter_quoted_strings(text: str) -> list[str]:
    """Quoted string contents inside a Jinja tag (Python/Jinja quoting)."""
    found: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch not in {'"', "'"}:
            i += 1
            continue
        triple = text[i : i + 3] == ch * 3
        quote = ch * 3 if triple else ch
        i += len(quote)
        buf: list[str] = []
        while i < n:
            if text.startswith(quote, i):
                i += len(quote)
                break
            if text[i] == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            buf.append(text[i])
            i += 1
        found.append("".join(buf))
    return found


def _sql_snippets_in_tag(body: str) -> list[str]:
    snippets: list[str] = []
    for content in _iter_quoted_strings(body):
        stripped = content.strip()
        if stripped and _SQLISH_RE.search(stripped):
            snippets.append(stripped)
    return snippets


def _newlines_kept(raw: str, fill: str) -> str:
    if "\n" not in raw:
        return fill
    parts = raw.split("\n")
    rebuilt: list[str] = []
    placed = False
    for index, part in enumerate(parts):
        if index == 0:
            rebuilt.append(fill if fill else " " * len(part) if part else "")
            placed = bool(fill)
            continue
        rebuilt.append("")
        if not placed and fill:
            rebuilt[-1] = fill
            placed = True
    return "\n".join(rebuilt)


def _spaces(raw: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in raw)


def _ident(raw: str, name: str) -> str:
    ident = name if name else "_jinja"
    if ident[0].isdigit():
        ident = "_" + ident
    if "\n" in raw:
        return _newlines_kept(raw, ident)
    if len(raw) >= len(ident):
        return ident + (" " * (len(raw) - len(ident)))
    return ident


def _emit_sql_snippets(snippets: list[str], raw: str) -> str:
    joined = "; ".join(snippets)
    if not joined.endswith(";"):
        joined += ";"
    if "\n" not in raw:
        return joined
    return joined + ("\n" * raw.count("\n"))


def _replacement(kind: str, body: str, raw: str) -> str:
    if kind == "comment":
        return _spaces(raw)
    snippets = _sql_snippets_in_tag(body)
    if snippets:
        return _emit_sql_snippets(snippets, raw)
    if kind == "statement":
        inner = body
        if inner.startswith("{%-"):
            inner = inner[3:]
        elif inner.startswith("{%"):
            inner = inner[2:]
        if inner.endswith("-%}"):
            inner = inner[:-3]
        elif inner.endswith("%}"):
            inner = inner[:-2]
        match = _TAG_WORD.match(inner.strip())
        keyword = match.group(0).lower() if match else ""
        if keyword in {"else", "elif"}:
            return _newlines_kept(raw, ";") if "\n" in raw else ";" + (" " * max(0, len(raw) - 1))
        return _spaces(raw)
    # expression
    inner = body
    if inner.startswith("{{-"):
        inner = inner[3:]
    elif inner.startswith("{{"):
        inner = inner[2:]
    if inner.endswith("-}}"):
        inner = inner[:-3]
    elif inner.endswith("}}"):
        inner = inner[:-2]
    match = _TAG_WORD.match(inner.strip())
    name = match.group(0).lower() if match else ""
    if name in _DIRECTIVE_EXPR:
        return _spaces(raw)
    args = _STRING_ARG.findall(inner)
    if name == "ref" and args:
        ident = "_ref_" + _IDENT_SAFE.sub("_", args[0])
    elif name == "source" and len(args) >= 2:
        ident = "_src_" + _IDENT_SAFE.sub("_", args[0]) + "_" + _IDENT_SAFE.sub("_", args[1])
    elif name == "this":
        ident = "_this"
    elif name:
        ident = "_" + _IDENT_SAFE.sub("_", name)
        if args:
            ident += "_" + _IDENT_SAFE.sub("_", args[0])
    else:
        ident = "_jinja"
    return _ident(raw, ident)
