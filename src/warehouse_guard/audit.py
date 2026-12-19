"""Append-only JSONL audit log."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from warehouse_guard.models import Verdict
from warehouse_guard.policy import Policy


def write_audit(
    policy: Policy,
    verdict: Verdict,
    *,
    protocol: str,
    payload: dict[str, Any] | None = None,
    cwd: str | None = None,
) -> Path | None:
    if not policy.audit_log:
        return None
    path = Path(policy.audit_log)
    if not path.is_absolute() and cwd:
        path = Path(cwd) / path
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "protocol": protocol,
        "decision": verdict.decision,
        "enforced_decision": verdict.enforced_decision,
        "mode": verdict.mode,
        "summary": verdict.summary,
        "findings": [finding.to_dict() for finding in verdict.findings],
        "source": verdict.source,
        "tool_name": (payload or {}).get("tool_name"),
        "hook_event_name": (payload or {}).get("hook_event_name"),
        "session_id": (payload or {}).get("session_id"),
        "cwd": cwd or (payload or {}).get("cwd"),
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, default=str) + "\n")
    return path
