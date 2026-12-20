from __future__ import annotations

import json

from warehouse_guard.cli import main


def test_check_sql_block_exit_code(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = main(["check", "--sql", "DROP TABLE prod.orders", "--cwd", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 20
    assert "WG001" in captured.out


def test_check_sql_allow_exit_code(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = main(["check", "--sql", "SELECT 1", "--cwd", str(tmp_path)])
    assert code == 0
    assert "No warehouse-guard rules matched." in capsys.readouterr().out


def test_check_hook_stdin(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "psql -c 'DROP TABLE prod.t'"},
        "cwd": str(tmp_path),
    }
    monkeypatch.setattr("sys.stdin", _Stdin(json.dumps(payload)))
    code = main(["check", "--cwd", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 0
    response = json.loads(captured.out)
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    audit = tmp_path / ".warehouse-guard" / "audit.jsonl"
    assert audit.is_file()
    record = json.loads(audit.read_text(encoding="utf-8").splitlines()[0])
    assert record["decision"] == "block"


def test_init_writes_policy_and_installs_hooks(tmp_path, capsys):
    code = main(["init", "--dir", str(tmp_path), "--install"])
    assert code == 0
    assert (tmp_path / "warehouse-guard.yaml").is_file()
    claude = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    cursor = json.loads((tmp_path / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    assert claude["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "warehouse-guard check"
    assert cursor["hooks"]["beforeShellExecution"][0]["command"] == "warehouse-guard check"
    out = capsys.readouterr().out
    assert "Claude Code hook" in out
    assert "Cursor hooks" in out


def test_eval_command_passes(capsys):
    code = main(["eval"])
    out = capsys.readouterr().out
    assert code == 0
    assert "catch rate: 100.0%" in out
    assert "false-positive rate: 0.0%" in out


def test_check_json_format_unchanged(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = main(["check", "--sql", "DROP TABLE prod.orders", "--format", "json", "--cwd", str(tmp_path)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 20
    assert payload["decision"] == "block"
    assert payload["rule_id"] == "WG001"
    assert "findings" in payload
    assert payload["findings"][0]["rule_id"] == "WG001"


class _Stdin:
    def __init__(self, text: str):
        self._text = text

    def read(self) -> str:
        return self._text

    def isatty(self) -> bool:
        return False
