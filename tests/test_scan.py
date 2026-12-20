from __future__ import annotations

import json

from warehouse_guard.cli import main
from warehouse_guard.locations import extract_python_snippets, offset_to_line_col, statement_ranges
from warehouse_guard.scan import infer_language, scan_document, scan_sql_text, scan_text


def test_scan_sql_drop_has_line_column_span(policy):
    sql = "SELECT id FROM staging.orders;\nDROP TABLE prod.orders;\nSELECT 1;\n"
    findings = scan_sql_text(sql, policy)
    drop = next(item for item in findings if item.rule_id == "WG001")
    assert drop.span is not None
    assert drop.span.start_line == 2
    assert drop.span.start_column == 1
    assert drop.decision == "block"


def test_scan_ignores_commented_drop(policy):
    sql = "-- DROP TABLE prod.orders\nSELECT id FROM prod.orders LIMIT 5\n"
    assert scan_sql_text(sql, policy) == []


def test_scan_python_sql_string_offsets(policy):
    code = 'def run():\n    q = "DROP TABLE prod.orders"\n    return q\n'
    findings = scan_text(code, policy, path="job.py", language="python")
    assert findings
    assert findings[0].rule_id == "WG001"
    assert findings[0].span is not None
    assert findings[0].span.start_line == 2
    assert findings[0].span.start_column >= 9


def test_scan_python_dbt_command_string(policy):
    code = 'cmd = "dbt run --full-refresh --target dev"\n'
    findings = scan_text(code, policy, path="run.py")
    assert any(item.rule_id == "WG003" for item in findings)
    assert findings[0].span is not None
    assert findings[0].span.start_line == 1


def test_scan_dbt_jinja_sql(policy):
    sql = "{{ config(materialized='table') }}\nDROP TABLE prod.orders\n"
    findings = scan_sql_text(sql, policy)
    assert any(item.rule_id == "WG001" for item in findings)
    drop = next(item for item in findings if item.rule_id == "WG001")
    assert drop.span is not None
    assert drop.span.start_line == 2


def test_scan_unbounded_select_star_is_warning(policy):
    sql = "SELECT * FROM prod.orders\n"
    findings = scan_sql_text(sql, policy)
    assert findings[0].decision == "ask"
    assert findings[0].span is not None
    assert findings[0].span.start_line == 1


def test_scan_document_json_shape(policy, tmp_path):
    path = tmp_path / "orders.sql"
    path.write_text("DELETE FROM staging.t\n", encoding="utf-8")
    result = scan_document(path.read_text(encoding="utf-8"), policy, path=str(path))
    assert result["language"] == "sql"
    diagnostic = result["diagnostics"][0]
    assert diagnostic["rule_id"] == "WG002"
    assert diagnostic["severity"] == "error"
    assert diagnostic["range"]["start"]["line"] == 1
    assert diagnostic["range"]["start"]["column"] == 1
    assert diagnostic["range"]["end"]["line"] >= 1
    assert "message" in diagnostic
    assert "suggestion" in diagnostic


def test_cli_scan_json_exit_block(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sql_path = tmp_path / "drop.sql"
    sql_path.write_text("DROP TABLE prod.orders;\n", encoding="utf-8")
    code = main(["scan", str(sql_path), "--cwd", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 20
    payload = json.loads(captured.out)
    assert payload["version"] == 1
    assert payload["tool"] == "warehouse-guard"
    diagnostic = payload["files"][0]["diagnostics"][0]
    assert diagnostic["rule_id"] == "WG001"
    assert diagnostic["range"]["start"]["line"] == 1


def test_cli_scan_stdin_python(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.stdin",
        _Stdin('spark.sql("TRUNCATE TABLE analytics_prod.orders")\n'),
    )
    code = main(["scan", "--stdin", "--filename", "job.py", "--cwd", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 20
    payload = json.loads(captured.out)
    assert payload["files"][0]["language"] == "python"
    assert payload["files"][0]["diagnostics"][0]["rule_id"] == "WG001"


def test_cli_scan_allow_is_exit_zero(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sql_path = tmp_path / "ok.sql"
    sql_path.write_text("SELECT id FROM staging.orders LIMIT 10;\n", encoding="utf-8")
    code = main(["scan", str(sql_path), "--cwd", str(tmp_path)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["files"][0]["diagnostics"] == []


def test_cli_scan_ask_exit_code(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sql_path = tmp_path / "star.sql"
    sql_path.write_text("SELECT * FROM prod.orders;\n", encoding="utf-8")
    code = main(["scan", str(sql_path), "--format", "text", "--cwd", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 10
    assert "WG006" in captured.out
    assert "ask" in captured.out


def test_cli_scan_missing_file(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = main(["scan", str(tmp_path / "missing.sql")])
    captured = capsys.readouterr()
    assert code == 2
    assert "file not found" in captured.err


def test_cli_scan_does_not_write_audit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sql_path = tmp_path / "drop.sql"
    sql_path.write_text("DROP TABLE prod.orders;\n", encoding="utf-8")
    main(["scan", str(sql_path), "--cwd", str(tmp_path)])
    assert not (tmp_path / ".warehouse-guard" / "audit.jsonl").exists()


def test_infer_language():
    assert infer_language("models/orders.sql") == "sql"
    assert infer_language("job.py") == "python"
    assert infer_language("model.sql.jinja") == "sql"
    assert infer_language("stdin", explicit="python") == "python"


def test_statement_ranges_split_on_semicolon():
    sql = "SELECT 1; DROP TABLE prod.orders;"
    ranges = statement_ranges(sql)
    assert len(ranges) == 2
    assert "DROP" in sql[ranges[1].start : ranges[1].end]


def test_offset_to_line_col_and_python_snippets():
    code = 'x = """\nDELETE FROM staging.t\n"""\n'
    line, col = offset_to_line_col(code, 0)
    assert (line, col) == (1, 1)
    snippets = extract_python_snippets(code)
    assert snippets
    assert "DELETE FROM staging.t" in snippets[0].text
    assert snippets[0].kind == "sql"


def test_scan_skips_f_strings(policy):
    code = 'q = f"DROP TABLE {name}"\n'
    assert scan_text(code, policy, path="job.py") == []


class _Stdin:
    def __init__(self, text: str):
        self._text = text

    def read(self) -> str:
        return self._text

    def isatty(self) -> bool:
        return False
