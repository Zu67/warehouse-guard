"""Detect and speak Claude Code and Cursor hook protocols."""

from __future__ import annotations

import json
from typing import Any, Literal

from warehouse_guard.models import Verdict

Protocol = Literal["claude", "cursor", "cursor-shell", "plain"]


def detect_protocol(payload: dict[str, Any], explicit: str | None = None) -> Protocol:
    if explicit in {"claude", "cursor", "cursor-shell", "plain"}:
        return explicit  # type: ignore[return-value]
    event = str(payload.get("hook_event_name") or payload.get("hookEventName") or "")
    if event == "PreToolUse" or payload.get("tool_use_id") and payload.get("tool_name") and event:
        if event[:1].isupper() or event == "PreToolUse":
            return "claude"
    if event in {"preToolUse", "beforeShellExecution", "beforeMCPExecution"}:
        return "cursor-shell" if event == "beforeShellExecution" else "cursor"
    if "command" in payload and "sandbox" in payload and "tool_name" not in payload:
        return "cursor-shell"
    if payload.get("tool_name") and "hookSpecificOutput" not in payload:
        # Cursor preToolUse includes model fields; Claude includes hook_event_name.
        if "permission_mode" in payload or event == "PreToolUse":
            return "claude"
        if "model" in payload or "tool_use_id" in payload:
            return "cursor"
        return "claude"
    if payload.get("tool_name") or payload.get("tool_input"):
        return "claude"
    return "plain"


def _reason(verdict: Verdict) -> str:
    if not verdict.findings:
        return verdict.summary
    parts = [f"{finding.rule_id}: {finding.reason}" for finding in verdict.findings]
    suggestion = verdict.findings[0].suggestion
    text = " ".join(parts)
    if suggestion:
        text = f"{text} Suggested alternative: {suggestion}"
    if verdict.mode == "dry-run" and verdict.decision != "allow":
        text = f"[dry-run] would {verdict.decision}: {text}"
    return text


def format_hook_response(protocol: Protocol, verdict: Verdict, payload: dict[str, Any]) -> dict[str, Any]:
    decision = verdict.enforced_decision
    reason = _reason(verdict)

    if protocol == "claude":
        mapped = {"allow": "allow", "ask": "ask", "block": "deny"}[decision]
        show_reason = decision != "allow" or verdict.decision != "allow"
        output: dict[str, Any] = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": mapped,
                "permissionDecisionReason": reason if show_reason else "warehouse-guard: allow",
            }
        }
        return output

    if protocol in {"cursor", "cursor-shell"}:
        mapped = {"allow": "allow", "ask": "ask", "block": "deny"}[decision]
        # Cursor preToolUse accepts "ask" in the schema but does not enforce it today.
        # Fail closed so an ask verdict cannot slip through as an implicit allow.
        tool_name = str(payload.get("tool_name") or "")
        if protocol == "cursor" and decision == "ask" and tool_name != "":
            mapped = "deny"
            reason = (
                f"{reason} Cursor preToolUse cannot prompt for confirmation, "
                "so warehouse-guard denied the call. Re-run from an approved shell prompt if this is intended."
            )
        return {
            "permission": mapped,
            "user_message": reason if mapped != "allow" else "",
            "agent_message": reason if mapped != "allow" else "",
        }

    return verdict.to_dict()


def dumps_response(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=True)


def parse_stdin_json(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None
