"""Map SQL/Python snippets to 1-indexed editor ranges."""

from __future__ import annotations

import re
from dataclasses import dataclass

from warehouse_guard.models import Finding, SourceSpan
from warehouse_guard.sqltext import WAREHOUSE_HINT_RE, looks_like_sql

_RULE_NEEDLES: dict[str, tuple[str, ...]] = {
    "WG001": (r"\bDROP\b", r"\bTRUNCATE\b"),
    "WG002": (r"\bDELETE\b", r"\bUPDATE\b", r"\bMERGE\b"),
    "WG003": (r"--full-refresh\b", r"(?<![\w-])-f(?![\w-])"),
    "WG004": (r"--target\b", r"(?<![\w-])-t(?![\w-])", r"\bDBT_TARGET\b"),
    "WG005": (
        r"\bINSERT\b",
        r"\bMERGE\b",
        r"\bCREATE\b",
        r"\bALTER\b",
        r"\bCOPY\b",
        r"\bUPDATE\b",
        r"\bDELETE\b",
    ),
    "WG006": (r"SELECT\s+\*",),
    "WG007": (r"\bDROP\b", r"\bTRUNCATE\b", r"\bDELETE\b", r"\bUPDATE\b", r"\bINSERT\b"),
}


@dataclass(frozen=True)
class TextRange:
    start: int
    end: int
    span: SourceSpan


def offset_to_line_col(text: str, offset: int) -> tuple[int, int]:
    offset = max(0, min(offset, len(text)))
    line = text.count("\n", 0, offset) + 1
    last_nl = text.rfind("\n", 0, offset)
    column = offset + 1 if last_nl < 0 else offset - last_nl
    return line, column


def line_col_to_offset(text: str, line: int, column: int) -> int:
    lines = text.splitlines(keepends=True)
    if not lines:
        return 0
    index = max(1, min(line, len(lines))) - 1
    offset = sum(len(item) for item in lines[:index])
    line_text = lines[index]
    col = max(1, column) - 1
    return offset + min(col, len(line_text))


def span_from_offsets(text: str, start: int, end: int) -> SourceSpan:
    start = max(0, min(start, len(text)))
    end = max(start, min(end, len(text)))
    start_line, start_column = offset_to_line_col(text, start)
    end_line, end_column = offset_to_line_col(text, end)
    if start == end:
        end_column = start_column + 1
    return SourceSpan(start_line, start_column, end_line, end_column)


def whole_file_span(text: str) -> SourceSpan:
    if not text:
        return SourceSpan(1, 1, 1, 1)
    return span_from_offsets(text, 0, len(text.rstrip("\n") or text))


def _tokenizer(dialect: str | None):
    try:
        from sqlglot.dialects.dialect import Dialect
        from sqlglot.tokens import Tokenizer
    except ImportError:
        return None
    if dialect:
        try:
            return Dialect.get_or_raise(dialect).tokenizer_class()
        except Exception:
            pass
    return Tokenizer()


def statement_ranges(text: str, dialects: list[str] | None = None) -> list[TextRange]:
    """Split SQL into statement ranges using sqlglot tokens when possible."""
    if not text.strip():
        return []
    try:
        from sqlglot.tokens import TokenType
    except ImportError:
        return [TextRange(0, len(text), whole_file_span(text))]

    dialects = dialects or [None]  # type: ignore[list-item]
    tokens = None
    for dialect in [*dialects, None]:
        tokenizer = _tokenizer(dialect)
        if tokenizer is None:
            continue
        try:
            tokens = tokenizer.tokenize(text)
            break
        except Exception:
            continue
    if not tokens:
        return [TextRange(0, len(text), whole_file_span(text))]

    ranges: list[TextRange] = []
    current: list = []
    for token in tokens:
        if token.token_type == TokenType.SEMICOLON:
            if current:
                ranges.append(_range_from_tokens(text, current))
                current = []
            continue
        current.append(token)
    if current:
        ranges.append(_range_from_tokens(text, current))
    return ranges or [TextRange(0, len(text), whole_file_span(text))]


def _range_from_tokens(text: str, tokens: list) -> TextRange:
    first, last = tokens[0], tokens[-1]
    start = int(first.start)
    end = int(last.end) + 1
    return TextRange(start, end, span_from_offsets(text, start, end))


def offset_span(inner: SourceSpan, container: SourceSpan) -> SourceSpan:
    """Translate a span relative to a snippet into file coordinates."""
    start_line = container.start_line + inner.start_line - 1
    end_line = container.start_line + inner.end_line - 1
    start_column = inner.start_column
    end_column = inner.end_column
    if inner.start_line == 1:
        start_column = container.start_column + inner.start_column - 1
    if inner.end_line == 1:
        end_column = container.start_column + inner.end_column - 1
    return SourceSpan(start_line, start_column, end_line, end_column)


def tighten_span(text: str, finding: Finding, span: SourceSpan) -> SourceSpan:
    """Prefer a keyword/evidence highlight that still sits inside ``span``."""
    start = line_col_to_offset(text, span.start_line, span.start_column)
    end = line_col_to_offset(text, span.end_line, span.end_column)
    snippet = text[start:end] if end > start else text
    located = locate_finding(snippet, finding)
    if located is None:
        return span
    inner_start = line_col_to_offset(snippet, located.start_line, located.start_column)
    inner_end = line_col_to_offset(snippet, located.end_line, located.end_column)
    return span_from_offsets(text, start + inner_start, start + inner_end)


def locate_finding(text: str, finding: Finding) -> SourceSpan | None:
    """Best-effort highlight when statement splitting does not assign a span."""
    evidence_sql = ""
    if isinstance(finding.evidence, dict):
        raw = finding.evidence.get("sql")
        if isinstance(raw, str) and raw.strip():
            evidence_sql = raw.strip()
    if evidence_sql:
        snippet = evidence_sql.splitlines()[0].strip()
        if len(snippet) >= 8:
            idx = text.find(snippet)
            if idx < 0:
                idx = text.lower().find(snippet.lower())
            if idx >= 0:
                return span_from_offsets(text, idx, idx + len(snippet))

    for pattern in _RULE_NEEDLES.get(finding.rule_id, ()):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return span_from_offsets(text, match.start(), match.end())
    return None


@dataclass(frozen=True)
class PythonSnippet:
    text: str
    start: int
    end: int
    span: SourceSpan
    kind: str  # "sql" | "command"


def extract_python_snippets(code: str) -> list[PythonSnippet]:
    """Return SQL and warehouse-CLI string literals with file offsets."""
    snippets: list[PythonSnippet] = []
    i = 0
    n = len(code)
    while i < n:
        ch = code[i]
        if ch in {"'", '"'}:
            prefix_start = i
            while prefix_start > 0 and code[prefix_start - 1].isalpha():
                prefix_start -= 1
            prefix = code[prefix_start:i].lower()
            quote = ch
            triple = code[i : i + 3] == quote * 3
            content_start = i + (3 if triple else 1)
            i = content_start
            buf: list[str] = []
            end = quote * 3 if triple else quote
            while i < n:
                if triple and code.startswith(end, i):
                    break
                if not triple and code[i] == quote:
                    break
                if code[i] == "\\" and i + 1 < n:
                    buf.append(code[i + 1])
                    i += 2
                    continue
                buf.append(code[i])
                i += 1
            content_end = i
            if triple and code.startswith(end, i):
                i += 3
            elif i < n and code[i] == quote:
                i += 1
            text = "".join(buf)
            if "f" in prefix:
                continue
            kind = _snippet_kind(text)
            if kind:
                snippets.append(
                    PythonSnippet(
                        text=text,
                        start=content_start,
                        end=content_end,
                        span=span_from_offsets(code, content_start, content_end),
                        kind=kind,
                    )
                )
            continue
        i += 1
    return snippets


def _snippet_kind(text: str) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    if looks_like_sql(stripped):
        return "sql"
    if WAREHOUSE_HINT_RE.search(stripped):
        return "command"
    return None
