"""Scan SQL and Python files into editor diagnostics with source spans."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from warehouse_guard import __version__
from warehouse_guard.analyze import analyze_sql
from warehouse_guard.engine import evaluate
from warehouse_guard.locations import (
    PythonSnippet,
    extract_python_snippets,
    locate_finding,
    offset_span,
    statement_ranges,
    tighten_span,
    whole_file_span,
)
from warehouse_guard.models import Decision, Finding, SourceSpan, stricter
from warehouse_guard.policy import Policy
from warehouse_guard.sqltext import looks_like_sql

SQL_SUFFIXES = {".sql", ".ddl", ".dml"}
PYTHON_SUFFIXES = {".py", ".pyw"}
SCAN_SCHEMA_VERSION = 1


def policy_search_dir(path: str, *, cwd: Path | None = None, explicit_policy: bool = False) -> Path:
    """Directory to start ``warehouse-guard.yaml`` lookup from.

    Nested policies live next to the file (or a parent), so search starts at
    the document path rather than a workspace-root ``--cwd``. An explicit
    ``--policy`` still uses ``cwd``.
    """
    base = Path(cwd) if cwd is not None else Path.cwd()
    if explicit_policy:
        return base
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        return candidate.resolve().parent
    except OSError:
        return base


def infer_language(path: str, explicit: str | None = None, text: str = "") -> str:
    if explicit in {"sql", "python"}:
        return explicit
    lowered = path.lower()
    if lowered.endswith(".sql.jinja") or lowered.endswith(".jinja.sql"):
        return "sql"
    suffix = Path(path).suffix.lower()
    if suffix in PYTHON_SUFFIXES:
        return "python"
    if suffix in SQL_SUFFIXES:
        return "sql"
    if looks_like_sql(text):
        return "sql"
    return "sql"


def _same_finding(left: Finding, right: Finding) -> bool:
    return (left.rule_id, left.decision, left.reason) == (right.rule_id, right.decision, right.reason)


def _severity(decision: Decision) -> str:
    if decision == "block":
        return "error"
    if decision == "ask":
        return "warning"
    return "info"


def _with_span(finding: Finding, span: SourceSpan) -> Finding:
    return finding if finding.span is not None else replace(finding, span=span)


def _attach_sql_spans(text: str, findings: list[Finding], policy: Policy, dialect_hint: str | None) -> list[Finding]:
    if not findings:
        return findings
    ranges = statement_ranges(text, policy.dialects)
    snippet_hits: list[tuple[SourceSpan, list[Finding]]] = []
    for rng in ranges:
        snippet = text[rng.start : rng.end]
        if not snippet.strip():
            continue
        snippet_hits.append((rng.span, analyze_sql(snippet, policy, dialect_hint=dialect_hint)))

    used: set[int] = set()
    attached: list[Finding] = []
    for finding in findings:
        span: SourceSpan | None = finding.span
        if span is None:
            for index, (rng_span, snippet_findings) in enumerate(snippet_hits):
                if index in used:
                    continue
                if any(_same_finding(finding, item) for item in snippet_findings):
                    span = rng_span
                    used.add(index)
                    break
        if span is None:
            span = locate_finding(text, finding)
        if span is None:
            span = whole_file_span(text)
        else:
            span = tighten_span(text, finding, span)
        attached.append(_with_span(finding, span))
    return attached


def scan_sql_text(text: str, policy: Policy, dialect_hint: str | None = None) -> list[Finding]:
    findings = analyze_sql(text, policy, dialect_hint=dialect_hint)
    return _attach_sql_spans(text, findings, policy, dialect_hint)


def _scan_python_snippet(snippet: PythonSnippet, policy: Policy, cwd: Path | None) -> list[Finding]:
    if snippet.kind == "sql":
        inner = scan_sql_text(snippet.text, policy)
        return [
            replace(finding, span=offset_span(finding.span, snippet.span) if finding.span else snippet.span)
            for finding in inner
        ]
    verdict = evaluate(snippet.text, policy=policy, cwd=cwd)
    return [_with_span(finding, snippet.span) for finding in verdict.findings]


def scan_python_text(text: str, policy: Policy, cwd: Path | None = None) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[tuple[str, str, str, tuple[int, int, int, int] | None]] = set()
    for snippet in extract_python_snippets(text):
        for finding in _scan_python_snippet(snippet, policy, cwd):
            span_key = (
                None
                if finding.span is None
                else (
                    finding.span.start_line,
                    finding.span.start_column,
                    finding.span.end_line,
                    finding.span.end_column,
                )
            )
            key = (finding.rule_id, finding.decision, finding.reason, span_key)
            if key in seen:
                continue
            seen.add(key)
            findings.append(finding)
    return findings


def scan_text(
    text: str,
    policy: Policy,
    *,
    path: str = "stdin.sql",
    language: str | None = None,
    cwd: str | Path | None = None,
) -> list[Finding]:
    kind = infer_language(path, language, text)
    working = Path(cwd) if cwd else None
    if kind == "python":
        return scan_python_text(text, policy, cwd=working)
    return scan_sql_text(text, policy)


def diagnostic_from_finding(finding: Finding, fallback: SourceSpan) -> dict[str, Any]:
    span = finding.span or fallback
    return {
        "rule_id": finding.rule_id,
        "rule_name": finding.rule_name,
        "decision": finding.decision,
        "severity": _severity(finding.decision),
        "message": finding.reason,
        "suggestion": finding.suggestion,
        "range": span.to_dict(),
        "evidence": finding.evidence,
    }


def scan_document(
    text: str,
    policy: Policy,
    *,
    path: str,
    language: str | None = None,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    kind = infer_language(path, language, text)
    findings = scan_text(text, policy, path=path, language=kind, cwd=cwd)
    fallback = whole_file_span(text)
    return {
        "path": path,
        "language": kind,
        "diagnostics": [diagnostic_from_finding(finding, fallback) for finding in findings],
    }


def scan_result(
    files: list[dict[str, Any]],
    *,
    policy: Policy,
) -> dict[str, Any]:
    return {
        "version": SCAN_SCHEMA_VERSION,
        "tool": "warehouse-guard",
        "tool_version": __version__,
        "files": files,
        "policy": policy.source_path,
    }


def worst_decision(files: list[dict[str, Any]]) -> Decision:
    decision: Decision = "allow"
    for item in files:
        for diagnostic in item.get("diagnostics") or []:
            value = diagnostic.get("decision")
            if value in {"allow", "ask", "block"}:
                decision = stricter(decision, value)
    return decision


def format_scan_text(result: dict[str, Any]) -> str:
    lines: list[str] = []
    for item in result.get("files") or []:
        path = item.get("path") or "<stdin>"
        diagnostics = item.get("diagnostics") or []
        if not diagnostics:
            lines.append(f"{path}: no warehouse-guard rules matched.")
            continue
        for diagnostic in diagnostics:
            rng = diagnostic.get("range") or {}
            start = rng.get("start") or {}
            line = start.get("line", 1)
            column = start.get("column", 1)
            rule = diagnostic.get("rule_id", "")
            decision = diagnostic.get("decision", "")
            message = diagnostic.get("message", "")
            lines.append(f"{path}:{line}:{column}: {rule} {decision}: {message}")
            suggestion = diagnostic.get("suggestion")
            if suggestion:
                lines.append(f"    suggestion: {suggestion}")
    if not lines:
        lines.append("No warehouse-guard rules matched.")
    return "\n".join(lines) + "\n"
