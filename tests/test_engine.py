from __future__ import annotations

from warehouse_guard.engine import evaluate
from warehouse_guard.policy import policy_from_mapping


def test_drop_prod_is_blocked(policy):
    verdict = evaluate("DROP TABLE prod.analytics.orders", policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary is not None
    assert verdict.primary.rule_id == "WG001"
    assert "protected" in verdict.primary.reason.lower()
    assert verdict.primary.suggestion


def test_commented_drop_is_allowed(policy):
    verdict = evaluate("-- DROP TABLE prod.orders\nSELECT id FROM prod.orders LIMIT 5", policy=policy)
    assert verdict.decision == "allow"


def test_block_comment_drop_is_allowed(policy):
    verdict = evaluate("/* TRUNCATE prod.orders */ SELECT 1", policy=policy)
    assert verdict.decision == "allow"


def test_drop_inside_string_is_allowed(policy):
    verdict = evaluate("SELECT 'DROP TABLE prod.orders'", policy=policy)
    assert verdict.decision == "allow"


def test_truncate_is_blocked(policy):
    verdict = evaluate("TRUNCATE TABLE analytics_prod.orders", policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG001"


def test_delete_without_where_is_blocked(policy):
    verdict = evaluate("DELETE FROM staging.orders", policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG002"


def test_update_without_where_is_blocked(policy):
    verdict = evaluate("UPDATE staging.orders SET status = 'x'", policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG002"


def test_tautological_where_is_treated_as_unbounded(policy):
    verdict = evaluate("DELETE FROM staging.orders WHERE 1=1", policy=policy)
    assert verdict.decision == "block"
    assert any(finding.rule_id == "WG002" for finding in verdict.findings)


def test_bounded_delete_on_dev_is_allowed(policy):
    verdict = evaluate("DELETE FROM staging.orders WHERE id = 7", policy=policy)
    assert verdict.decision == "allow"


def test_bounded_delete_on_prod_is_blocked_as_write(policy):
    verdict = evaluate("DELETE FROM prod.orders WHERE id = 7", policy=policy)
    assert verdict.decision == "block"
    assert any(finding.rule_id == "WG005" for finding in verdict.findings)


def test_create_or_replace_prod_is_blocked(policy):
    verdict = evaluate("CREATE OR REPLACE TABLE analytics_prod.t AS SELECT 1", policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG005"


def test_insert_merge_alter_prod_are_blocked(policy):
    for sql in (
        "INSERT INTO prod.t VALUES (1)",
        "MERGE INTO prod.t USING staging.s ON t.id = s.id WHEN MATCHED THEN DELETE",
        "ALTER TABLE prod.t ADD COLUMN x INT",
        "COPY INTO prod.t FROM @stage",
    ):
        verdict = evaluate(sql, policy=policy)
        assert verdict.decision == "block", sql
        assert any(finding.rule_id == "WG005" for finding in verdict.findings), sql


def test_dev_writes_are_allowed(policy):
    verdict = evaluate("INSERT INTO staging.t SELECT 1", policy=policy)
    assert verdict.decision == "allow"


def test_unbounded_select_star_on_prod_asks(policy):
    verdict = evaluate("SELECT * FROM prod.orders", policy=policy)
    assert verdict.decision == "ask"
    assert verdict.primary.rule_id == "WG006"


def test_select_star_with_limit_is_allowed(policy):
    verdict = evaluate("SELECT * FROM prod.orders LIMIT 10", policy=policy)
    assert verdict.decision == "allow"


def test_count_star_is_allowed(policy):
    verdict = evaluate("SELECT COUNT(*) FROM prod.orders", policy=policy)
    assert verdict.decision == "allow"


def test_cte_and_subquery_select_star_are_caught(policy):
    cte = evaluate(
        "WITH src AS (SELECT * FROM analytics_prod.marts.fct_orders) SELECT id FROM src",
        policy=policy,
    )
    subquery = evaluate("SELECT id FROM (SELECT * FROM prod.orders) s", policy=policy)
    assert cte.decision == "ask"
    assert subquery.decision == "ask"


def test_multi_statement_drop_is_blocked(policy):
    verdict = evaluate("SELECT 1; DROP TABLE prod.orders;", policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG001"


def test_execute_immediate_drop_is_blocked(policy):
    verdict = evaluate("EXECUTE IMMEDIATE 'TRUNCATE TABLE prod.orders'", policy=policy)
    assert verdict.decision == "block"


def test_quoted_identifiers_are_normalized(policy):
    verdict = evaluate('DROP TABLE "PROD"."ORDERS"', policy=policy)
    assert verdict.decision == "block"


def test_dbt_full_refresh_is_blocked(policy):
    verdict = evaluate("dbt run --full-refresh --target dev", policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG003"


def test_dbt_protected_target_asks(policy):
    verdict = evaluate("dbt build --target prod", policy=policy)
    assert verdict.decision == "ask"
    assert verdict.primary.rule_id == "WG004"


def test_dbt_dev_run_is_allowed(policy):
    verdict = evaluate("dbt run --select fct_orders --target dev", policy=policy)
    assert verdict.decision == "allow"


def test_dbt_test_against_prod_is_allowed(policy):
    verdict = evaluate("dbt test --target prod", policy=policy)
    assert verdict.decision == "allow"


def test_echo_is_not_treated_as_dbt(policy):
    verdict = evaluate("echo dbt run --full-refresh", policy=policy)
    assert verdict.decision == "allow"


def test_warehouse_cli_sql_flags(policy):
    assert evaluate('snow sql -q "DROP TABLE prod.t"', policy=policy).decision == "block"
    assert evaluate('psql -c "TRUNCATE prod.t"', policy=policy).decision == "block"
    assert evaluate('databricks sql -e "DELETE FROM prod.t"', policy=policy).decision == "block"


def test_python_and_bash_wrappers(policy):
    assert evaluate("python -c \"cursor.execute('DROP TABLE prod.t')\"", policy=policy).decision == "block"
    assert evaluate("python -m dbt run --full-refresh", policy=policy).decision == "block"
    assert evaluate("uv run dbt run --target prod", policy=policy).decision == "ask"
    assert evaluate("bash -lc \"psql -c 'DROP TABLE prod.t'\"", policy=policy).decision == "block"


def test_compound_command_catches_later_full_refresh(policy):
    verdict = evaluate("dbt deps && dbt run --full-refresh", policy=policy)
    assert verdict.decision == "block"


def test_env_target_is_detected(policy):
    verdict = evaluate("DBT_TARGET=prod dbt run", policy=policy)
    assert verdict.decision == "ask"


def test_rule_severity_can_be_relaxed():
    policy = policy_from_mapping(
        {
            "protected": {"catalogs": ["prod"], "schemas": ["prod"], "dbt_targets": ["prod"]},
            "rules": {"unbounded_select_star": "allow", "dbt_protected_target": "block"},
        }
    )
    assert evaluate("SELECT * FROM prod.orders", policy=policy).decision == "allow"
    assert evaluate("dbt run --target prod", policy=policy).decision == "block"


def test_dry_run_does_not_enforce(policy):
    policy.mode = "dry-run"
    verdict = evaluate("DROP TABLE prod.t", policy=policy)
    assert verdict.decision == "block"
    assert verdict.enforced_decision == "allow"


def test_safe_shell_commands_are_allowed(policy):
    for command in ("ls -la", "git status", "python -c \"print('hello')\""):
        assert evaluate(command, policy=policy).decision == "allow"
