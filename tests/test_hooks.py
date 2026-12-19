from __future__ import annotations

import json

import pytest

from warehouse_guard.engine import evaluate_hook
from warehouse_guard.hooks import detect_protocol, format_hook_response


def test_detect_claude_pretooluse():
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "permission_mode": "default",
    }
    assert detect_protocol(payload) == "claude"


def test_detect_cursor_before_shell():
    payload = {"command": "ls", "cwd": "/tmp", "sandbox": False}
    assert detect_protocol(payload) == "cursor-shell"


def test_detect_cursor_pretooluse():
    payload = {
        "tool_name": "Write",
        "tool_input": {"file_path": "x.sql", "contents": "SELECT 1"},
        "tool_use_id": "abc",
        "model": "cursor",
    }
    assert detect_protocol(payload) == "cursor"


def test_claude_deny_response(policy):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "dbt run --full-refresh"},
        "permission_mode": "default",
    }
    verdict = evaluate_hook(payload, policy=policy)
    response = format_hook_response("claude", verdict, payload)
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "WG003" in response["hookSpecificOutput"]["permissionDecisionReason"]


def test_claude_ask_response(policy):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "dbt run --target prod"},
    }
    verdict = evaluate_hook(payload, policy=policy)
    response = format_hook_response("claude", verdict, payload)
    assert response["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_cursor_shell_ask_is_preserved(policy):
    payload = {"command": "dbt run --target prod", "cwd": "/tmp", "sandbox": False}
    verdict = evaluate_hook(payload, policy=policy)
    response = format_hook_response("cursor-shell", verdict, payload)
    assert response["permission"] == "ask"


def test_cursor_pretooluse_ask_fails_closed(policy):
    payload = {
        "tool_name": "Write",
        "tool_input": {"file_path": "/tmp/q.sql", "contents": "SELECT * FROM prod.orders"},
        "model": "cursor",
    }
    verdict = evaluate_hook(payload, policy=policy)
    response = format_hook_response("cursor", verdict, payload)
    assert verdict.decision == "ask"
    assert response["permission"] == "deny"


def test_write_of_sql_drop_is_blocked(policy):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {
            "file_path": "/repo/models/danger.sql",
            "contents": "DROP TABLE prod.orders;",
        },
    }
    verdict = evaluate_hook(payload, policy=policy)
    assert verdict.decision == "block"


def test_dry_run_hook_allows(policy):
    policy.mode = "dry-run"
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "DROP TABLE prod.t"},
    }
    verdict = evaluate_hook(payload, policy=policy)
    response = format_hook_response("claude", verdict, payload)
    assert verdict.decision == "block"
    assert response["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "[dry-run]" in response["hookSpecificOutput"]["permissionDecisionReason"]


def test_hook_json_roundtrip_is_serializable(policy):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    verdict = evaluate_hook(payload, policy=policy)
    json.dumps(format_hook_response("claude", verdict, payload))


_FAKE_JINJA_DROP = "SELECT '{{' AS a; DROP TABLE prod.orders; SELECT '}}' AS b"
_COMMENT_JINJA_DROP = "SELECT 1 /* {{ */; DROP TABLE prod.orders; /* }} */"
_PRE_HOOK_DROP = "{{ config(pre_hook='DROP TABLE prod.orders') }} SELECT 1"
_BACKSLASH_JINJA_DROP = r"SELECT 'a\'; SELECT '{{' AS a; DROP TABLE prod.orders; SELECT '}}' AS b; SELECT 'b\'"


@pytest.mark.parametrize(
    "sql",
    [_FAKE_JINJA_DROP, _COMMENT_JINJA_DROP, _PRE_HOOK_DROP, _BACKSLASH_JINJA_DROP],
)
def test_claude_bash_blocks_jinja_bypass_attempts(policy, sql):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": f"snowsql -q {sql!r}"},
        "permission_mode": "default",
    }
    verdict = evaluate_hook(payload, policy=policy)
    response = format_hook_response("claude", verdict, payload)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG001"
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    "sql",
    [_FAKE_JINJA_DROP, _COMMENT_JINJA_DROP, _PRE_HOOK_DROP, _BACKSLASH_JINJA_DROP],
)
def test_claude_write_blocks_jinja_bypass_attempts(policy, sql):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "/repo/models/bypass.sql", "contents": sql},
    }
    verdict = evaluate_hook(payload, policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG001"


@pytest.mark.parametrize(
    "sql",
    [_FAKE_JINJA_DROP, _COMMENT_JINJA_DROP, _PRE_HOOK_DROP, _BACKSLASH_JINJA_DROP],
)
def test_cursor_shell_blocks_jinja_bypass_attempts(policy, sql):
    payload = {"command": f"databricks sql -e {sql!r}", "cwd": "/tmp", "sandbox": False}
    verdict = evaluate_hook(payload, policy=policy)
    response = format_hook_response("cursor-shell", verdict, payload)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG001"
    assert response["permission"] == "deny"
