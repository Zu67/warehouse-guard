"""Evaluate SQL, shell commands, and hook payloads against policy."""

from __future__ import annotations

from pathlib import Path

from warehouse_guard.analyze import Finding, analyze_sql
from warehouse_guard.extract import DbtInvocation, Extraction, extract_from_hook_payload, extract_from_text
from warehouse_guard.models import Decision, Verdict, stricter
from warehouse_guard.policy import RULE_IDS, Policy, load_policy


def _dbt_findings(invocation: DbtInvocation, policy: Policy) -> list[Finding]:
    findings: list[Finding] = []
    sub = invocation.subcommand or "command"
    if invocation.full_refresh and (invocation.subcommand in {None, "run", "build", "seed", "snapshot", "retry"}):
        decision = policy.severity("dbt_full_refresh")
        if decision != "allow":
            findings.append(
                Finding(
                    rule_id=RULE_IDS["dbt_full_refresh"],
                    rule_name="dbt_full_refresh",
                    decision=decision,
                    reason=f"dbt {sub} --full-refresh rebuilds incremental models from scratch.",
                    suggestion="Drop --full-refresh and run a normal incremental dbt build against a dev target.",
                    evidence={"command": invocation.raw, "subcommand": invocation.subcommand},
                )
            )
    target = (invocation.target or "").strip().lower()
    write_commands = {None, "run", "build", "seed", "snapshot", "retry", "run-operation"}
    if target and target in policy.protected_dbt_targets and invocation.subcommand in write_commands:
        decision = policy.severity("dbt_protected_target")
        if decision != "allow":
            findings.append(
                Finding(
                    rule_id=RULE_IDS["dbt_protected_target"],
                    rule_name="dbt_protected_target",
                    decision=decision,
                    reason=f"dbt {sub} is targeting protected environment '{invocation.target}'.",
                    suggestion="Use --target dev (or another non-prod target) and promote through CI.",
                    evidence={"command": invocation.raw, "target": invocation.target},
                )
            )
    return findings


def _unread_file_findings(paths: list[str], policy: Policy) -> list[Finding]:
    findings: list[Finding] = []
    decision = policy.unparsed_sql
    if decision == "allow":
        return findings
    for path in paths:
        findings.append(
            Finding(
                rule_id=RULE_IDS["unparsed_sql"],
                rule_name="unparsed_sql",
                decision=decision,
                reason=f"Warehouse CLI referenced SQL file '{path}', which could not be read for inspection.",
                suggestion="Inline the SQL with -q/-c, or have a human review the file before the agent runs it.",
                evidence={"path": path},
            )
        )
    return findings


def _dedupe(findings: list[Finding]) -> list[Finding]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[Finding] = []
    for finding in findings:
        key = (finding.rule_id, finding.decision, finding.reason)
        if key in seen:
            continue
        seen.add(key)
        unique.append(finding)
    unique.sort(key=lambda item: {"block": 0, "ask": 1, "allow": 2}[item.decision])
    return unique


def evaluate_extraction(extraction: Extraction, policy: Policy, source: str = "") -> Verdict:
    findings: list[Finding] = []
    for invocation in extraction.dbt_invocations:
        findings.extend(_dbt_findings(invocation, policy))
    for snippet in extraction.sql_snippets:
        findings.extend(analyze_sql(snippet.sql, policy, dialect_hint=snippet.dialect_hint))
    findings.extend(_unread_file_findings(extraction.unread_sql_files, policy))
    findings = _dedupe(findings)

    decision: Decision = "allow"
    for finding in findings:
        decision = stricter(decision, finding.decision)

    if not findings:
        summary = "No warehouse-guard rules matched."
    else:
        primary = findings[0]
        summary = f"{primary.rule_id} {primary.decision}: {primary.reason}"

    enforced: Decision = "allow" if policy.dry_run else decision
    return Verdict(
        decision=decision,
        findings=findings,
        summary=summary,
        mode=policy.mode,
        enforced_decision=enforced,
        source=source or extraction.raw,
    )


def evaluate(
    text: str,
    policy: Policy | None = None,
    cwd: str | Path | None = None,
) -> Verdict:
    active = policy or load_policy()
    working = Path(cwd) if cwd else None
    extraction = extract_from_text(text, cwd=working)
    return evaluate_extraction(extraction, active, source=text)


def evaluate_hook(
    payload: dict,
    policy: Policy | None = None,
    cwd: str | Path | None = None,
) -> Verdict:
    active = policy or load_policy()
    working = Path(cwd) if cwd else None
    extraction = extract_from_hook_payload(payload, cwd=working)
    return evaluate_extraction(extraction, active, source=extraction.raw)
