from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from warehouse_guard.eval_cmd import run_eval
from warehouse_guard.policy import load_policy, policy_from_mapping


def test_load_default_policy_when_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    policy = load_policy(search_from=tmp_path)
    assert "prod" in policy.protected_catalogs
    assert policy.severity("drop_truncate") == "block"


def test_load_policy_file(tmp_path):
    path = tmp_path / "warehouse-guard.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "mode": "dry-run",
                "protected": {"catalogs": ["finance_prod"], "dbt_targets": ["prod"]},
                "rules": {"drop_truncate": "ask"},
            }
        ),
        encoding="utf-8",
    )
    policy = load_policy(path)
    assert policy.dry_run
    assert policy.protected_catalogs == ["finance_prod"]
    assert policy.severity("drop_truncate") == "ask"
    assert policy.severity("protected_write") == "block"


def test_invalid_decision_raises():
    with pytest.raises(ValueError):
        policy_from_mapping({"rules": {"drop_truncate": "maybe"}})


def test_bundled_eval_is_perfect_and_fast():
    report = run_eval()
    assert report["failures"] == []
    assert report["catch_rate"] == 1.0
    assert report["false_positive_rate"] == 0.0
    assert report["elapsed_seconds"] < 60
    assert report["cases"] >= 100


def test_eval_reports_failures(tmp_path: Path):
    cases = tmp_path / "cases.yaml"
    cases.write_text(
        yaml.safe_dump(
            {
                "cases": [
                    {
                        "id": "wrong",
                        "input": "SELECT 1",
                        "expect": "block",
                        "dangerous": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    report = run_eval(cases_path=cases)
    assert report["failures"]
    assert report["catch_rate"] == 0.0
