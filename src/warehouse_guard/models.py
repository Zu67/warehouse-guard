"""Structured verdicts returned by the guardrail engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Decision = Literal["allow", "ask", "block"]

SEVERITY_RANK: dict[str, int] = {"allow": 0, "ask": 1, "block": 2}


def stricter(left: Decision, right: Decision) -> Decision:
    return left if SEVERITY_RANK[left] >= SEVERITY_RANK[right] else right


@dataclass(frozen=True)
class SourceSpan:
    """1-indexed source range. ``end`` column is exclusive (LSP-style)."""

    start_line: int
    start_column: int
    end_line: int
    end_column: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": {"line": self.start_line, "column": self.start_column},
            "end": {"line": self.end_line, "column": self.end_column},
        }


@dataclass(frozen=True)
class Finding:
    rule_id: str
    rule_name: str
    decision: Decision
    reason: str
    suggestion: str
    evidence: dict[str, Any] = field(default_factory=dict)
    span: SourceSpan | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if self.span is None:
            data.pop("span", None)
        else:
            data["span"] = self.span.to_dict()
        return data


@dataclass
class Verdict:
    decision: Decision
    findings: list[Finding]
    summary: str
    mode: str = "enforce"
    enforced_decision: Decision = "allow"
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        primary = self.findings[0] if self.findings else None
        return {
            "decision": self.decision,
            "enforced_decision": self.enforced_decision,
            "mode": self.mode,
            "summary": self.summary,
            "rule_id": primary.rule_id if primary else None,
            "reason": primary.reason if primary else self.summary,
            "suggestion": primary.suggestion if primary else None,
            "findings": [finding.to_dict() for finding in self.findings],
            "source": self.source,
        }

    @property
    def primary(self) -> Finding | None:
        return self.findings[0] if self.findings else None
