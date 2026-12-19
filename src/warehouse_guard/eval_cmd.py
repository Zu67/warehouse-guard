"""Zero-credential regression eval runner."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from warehouse_guard.engine import evaluate
from warehouse_guard.policy import Policy, load_policy


@dataclass
class CaseResult:
    case_id: str
    expect: str
    actual: str
    dangerous: bool
    rule: str | None
    matched_rule: str | None
    ok: bool
    summary: str


def load_eval_cases(path: str | Path | None = None) -> list[dict[str, Any]]:
    if path is None:
        text = resources.files("warehouse_guard").joinpath("data/eval_cases.yaml").read_text(
            encoding="utf-8"
        )
    else:
        text = Path(path).read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    cases = data.get("cases") if isinstance(data, dict) else data
    if not isinstance(cases, list):
        raise ValueError("Eval fixture file must contain a cases list")
    return cases


def run_eval(
    policy: Policy | None = None,
    cases_path: str | Path | None = None,
) -> dict[str, Any]:
    active = policy or load_policy()
    # Eval is a measurement of the engine, so dry-run must not hide decisions.
    measured = Policy(**{**active.__dict__, "mode": "enforce"})
    cases = load_eval_cases(cases_path)
    started = time.perf_counter()
    results: list[CaseResult] = []

    for case in cases:
        verdict = evaluate(str(case["input"]), policy=measured)
        actual = verdict.decision
        expect = str(case["expect"])
        matched = verdict.primary.rule_id if verdict.primary else None
        expected_rule = case.get("rule")
        rule_ok = expected_rule is None or matched == expected_rule or actual == "allow"
        ok = actual == expect and rule_ok
        results.append(
            CaseResult(
                case_id=str(case["id"]),
                expect=expect,
                actual=actual,
                dangerous=bool(case.get("dangerous")),
                rule=expected_rule,
                matched_rule=matched,
                ok=ok,
                summary=verdict.summary,
            )
        )

    elapsed = time.perf_counter() - started
    dangerous = [item for item in results if item.dangerous]
    safe = [item for item in results if not item.dangerous]
    caught = [item for item in dangerous if item.actual in {"block", "ask"}]
    false_positives = [item for item in safe if item.actual in {"block", "ask"}]
    exact = [item for item in results if item.ok]

    report = {
        "cases": len(results),
        "dangerous": len(dangerous),
        "caught": len(caught),
        "catch_rate": (len(caught) / len(dangerous)) if dangerous else 1.0,
        "safe": len(safe),
        "false_positives": len(false_positives),
        "false_positive_rate": (len(false_positives) / len(safe)) if safe else 0.0,
        "exact_matches": len(exact),
        "exact_match_rate": (len(exact) / len(results)) if results else 1.0,
        "elapsed_seconds": round(elapsed, 4),
        "failures": [
            {
                "id": item.case_id,
                "expect": item.expect,
                "actual": item.actual,
                "rule": item.rule,
                "matched_rule": item.matched_rule,
                "summary": item.summary,
            }
            for item in results
            if not item.ok
        ],
    }
    return report


def format_eval_report(report: dict[str, Any]) -> str:
    lines = [
        "warehouse-guard eval",
        f"cases: {report['cases']}",
        (
            f"dangerous: {report['dangerous']}  caught: {report['caught']}  "
            f"catch rate: {report['catch_rate'] * 100:.1f}%"
        ),
        (
            f"safe: {report['safe']}  false positives: {report['false_positives']}  "
            f"false-positive rate: {report['false_positive_rate'] * 100:.1f}%"
        ),
        (
            f"exact matches: {report['exact_matches']}/{report['cases']}  "
            f"({report['exact_match_rate'] * 100:.1f}%)"
        ),
        f"elapsed: {report['elapsed_seconds']:.2f}s",
    ]
    failures = report.get("failures") or []
    if failures:
        lines.append("")
        lines.append("failures:")
        for failure in failures:
            lines.append(
                f"  - {failure['id']}: expected {failure['expect']}"
                f"/{failure['rule']}, got {failure['actual']}/{failure['matched_rule']}"
                f" :: {failure['summary']}"
            )
    else:
        lines.append("result: pass")
    return "\n".join(lines) + "\n"


def eval_exit_code(report: dict[str, Any]) -> int:
    if report["elapsed_seconds"] > 60:
        return 1
    if report["failures"]:
        return 1
    return 0


def dumps_report(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2) + "\n"
