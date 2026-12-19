"""Generate a starter policy and hook snippets for Claude Code and Cursor."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from warehouse_guard.policy import default_policy_text

CLAUDE_SNIPPET = {
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Bash|PowerShell|Write|Edit",
                "hooks": [
                    {
                        "type": "command",
                        "command": "warehouse-guard check",
                    }
                ],
            }
        ]
    }
}

CURSOR_SNIPPET = {
    "version": 1,
    "hooks": {
        "beforeShellExecution": [
            {
                "command": "warehouse-guard check",
                "failClosed": True,
            }
        ],
        "preToolUse": [
            {
                "command": "warehouse-guard check",
                "matcher": "Write|Edit",
                "failClosed": True,
            }
        ],
    },
}


def _merge_claude(existing: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    hooks = dict(merged.get("hooks") or {})
    pre = list(hooks.get("PreToolUse") or [])
    already = json.dumps(CLAUDE_SNIPPET["hooks"]["PreToolUse"][0], sort_keys=True)
    if not any(json.dumps(item, sort_keys=True) == already for item in pre):
        pre.append(CLAUDE_SNIPPET["hooks"]["PreToolUse"][0])
    hooks["PreToolUse"] = pre
    merged["hooks"] = hooks
    return merged


def _merge_cursor(existing: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    merged.setdefault("version", 1)
    hooks = dict(merged.get("hooks") or {})
    for event, entries in CURSOR_SNIPPET["hooks"].items():
        current = list(hooks.get(event) or [])
        for entry in entries:
            if entry not in current:
                current.append(entry)
        hooks[event] = current
    merged["hooks"] = hooks
    return merged


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def run_init(directory: Path, install: bool = False, force: bool = False) -> str:
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    policy_path = directory / "warehouse-guard.yaml"
    lines: list[str] = []

    if policy_path.exists() and not force:
        lines.append(f"Policy already exists: {policy_path}")
    else:
        policy_path.write_text(default_policy_text(), encoding="utf-8")
        lines.append(f"Wrote starter policy: {policy_path}")

    lines.append("")
    lines.append("Claude Code hook (.claude/settings.json):")
    lines.append(json.dumps(CLAUDE_SNIPPET, indent=2))
    lines.append("")
    lines.append("Cursor hooks (.cursor/hooks.json):")
    lines.append(json.dumps(CURSOR_SNIPPET, indent=2))
    lines.append("")
    lines.append("Install warehouse-guard on PATH first, for example:")
    lines.append("  pip install warehouse-guard")
    lines.append("  uvx warehouse-guard check")

    if install:
        claude_path = directory / ".claude" / "settings.json"
        existing_claude: dict[str, Any] = {}
        if claude_path.is_file():
            existing_claude = json.loads(claude_path.read_text(encoding="utf-8") or "{}")
        _write_json(claude_path, _merge_claude(existing_claude))
        lines.append(f"Installed Claude Code hook: {claude_path}")

        cursor_path = directory / ".cursor" / "hooks.json"
        existing_cursor: dict[str, Any] = {}
        if cursor_path.is_file():
            existing_cursor = json.loads(cursor_path.read_text(encoding="utf-8") or "{}")
        _write_json(cursor_path, _merge_cursor(existing_cursor))
        lines.append(f"Installed Cursor hooks: {cursor_path}")

    return "\n".join(lines) + "\n"
