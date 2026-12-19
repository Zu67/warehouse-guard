"""Mask dbt/Jinja so sqlglot can see the SQL underneath.

This does not execute Jinja. Tags become spaces or SQL-safe identifiers so
``{{ config(...) }} DROP TABLE prod.orders`` still parses as DROP, while
``SELECT id FROM {{ ref('orders') }}`` stays a harmless SELECT.
"""

from __future__ import annotations

import re

_DIRECTIVE_EXPR = frozenset({"config", "exceptions", "return", "log", "do"})
_TAG_WORD = re.compile(r"[A-Za-z_]\w*")
_STRING_ARG = re.compile(r"""['"]([A-Za-z_][\w]*)['"]""")
_IDENT_SAFE = re.compile(r"[^A-Za-z0-9_]+")


def contains_jinja(text: str) -> bool:
    return "{{" in text or "{%" in text or "{#" in text


def mask_jinja(text: str) -> str:
    """Replace Jinja tags with SQL-safe placeholders. Newlines are preserved."""
    if not contains_jinja(text):
        return text
    spans = _scan(text)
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


def _scan(text: str) -> list[tuple[int, int, str, str]]:
    spans: list[tuple[int, int, str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "{":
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


def _newlines_kept(raw: str, fill: str) -> str:
    if "\n" not in raw:
        return fill
    parts = raw.split("\n")
    # Keep line structure so later SQL on its own line still parses.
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


def _replacement(kind: str, body: str, raw: str) -> str:
    if kind == "comment":
        return _spaces(raw)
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
