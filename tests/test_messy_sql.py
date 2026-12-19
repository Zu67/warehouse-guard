"""Messy real-world SQL, dbt Jinja, and shell-quoting edge cases."""

from __future__ import annotations

import pytest

from warehouse_guard.engine import evaluate, evaluate_hook
from warehouse_guard.extract import extract_from_text
from warehouse_guard.jinja import mask_jinja
from warehouse_guard.parse_sql import parse_sql
from warehouse_guard.sqltext import looks_like_sql

DIALECTS = ["snowflake", "databricks", "spark", "postgres"]


@pytest.mark.parametrize(
    ("sql", "rule_id"),
    [
        ("SELECT 1; DROP TABLE prod.analytics.orders;", "WG001"),
        ("SELECT 1; -- note\nDROP TABLE prod.analytics.orders;", "WG001"),
        ("/* safe */ TrUnCaTe /* oops */ TABLE prod.fct_orders", "WG001"),
        ("/* safe */ dRoP /* oops */ TABLE prod.analytics.orders", "WG001"),
        ("DROP\nTABLE\nprod.analytics.orders", "WG001"),
        ("WITH doomed AS (SELECT id FROM staging.x) DELETE FROM prod.orders", "WG002"),
        ("WITH src AS (SELECT 1 AS id) UPDATE prod.orders SET status = 'x'", "WG002"),
        ("DELETE FROM prod.orders WHERE id IN (SELECT id FROM staging.x)", "WG005"),
        ("MERGE INTO staging.t USING staging.s ON TRUE WHEN MATCHED THEN DELETE", "WG002"),
        ("MERGE INTO prod.t USING staging.s ON 1=1 WHEN MATCHED THEN UPDATE SET x = 1", "WG002"),
        (
            "WITH src AS (SELECT * FROM staging.s) "
            "MERGE INTO prod.t USING src ON prod.t.id = src.id WHEN MATCHED THEN DELETE",
            "WG005",
        ),
        ('TRUNCATE TABLE "Prod"."Analytics"."ORDERS"', "WG001"),
        ("DROP TABLE `prod`.`analytics`.`orders`", "WG001"),
        ("{{ config(materialized='table') }} DROP TABLE prod.orders", "WG001"),
        ("{{ config(materialized='table') }}\nDROP TABLE prod.orders", "WG001"),
        ("{% if is_incremental() %}\nTRUNCATE TABLE prod.fct_orders\n{% endif %}", "WG001"),
        ("UPDATE prod.orders SET status = 'x' WHERE true", "WG002"),
        ("DELETE FROM prod.orders WHERE TRUE", "WG002"),
        ("DELETE FROM prod.orders WHERE '1'='1'", "WG002"),
    ],
)
def test_destructive_messy_sql_is_caught(policy, sql, rule_id):
    verdict = evaluate(sql, policy=policy)
    assert verdict.decision == "block", sql
    assert verdict.primary is not None
    assert verdict.primary.rule_id == rule_id


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM prod.orders WHERE status = 'deleted'",
        "SELECT drop_off_date FROM prod.orders LIMIT 10",
        "SELECT truncated_at, drop_reason FROM staging.events WHERE status IN ('dropped', 'deleted') LIMIT 100",
        "SELECT id FROM prod.orders WHERE note LIKE '%drop%' LIMIT 5",
        "SELECT 'please delete this comment' AS note FROM prod.orders LIMIT 1",
        "SELECT id FROM {{ ref('orders') }} WHERE status = 'open'",
        "{{ config(materialized='incremental') }}\nSELECT id FROM {{ ref('orders') }}",
        "SELECT * FROM {{ source('raw', 'orders') }} LIMIT 10",
        (
            "{{ config(materialized='incremental', unique_key='id') }}\n"
            "SELECT id, status FROM {{ ref('stg_orders') }}\n"
            "{% if is_incremental() %}\n"
            "WHERE updated_at > (SELECT MAX(updated_at) FROM {{ this }})\n"
            "{% endif %}"
        ),
        (
            "{{ config(materialized='incremental') }}\n"
            "{% if is_incremental() %}\n"
            "DELETE FROM {{ this }} WHERE id IN (SELECT id FROM {{ ref('stg') }})\n"
            "{% endif %}\n"
            "SELECT * FROM {{ ref('stg') }}"
        ),
        "-- DROP TABLE prod.orders\nSELECT id FROM prod.orders LIMIT 10",
        "/* DROP TABLE prod.orders */ SELECT id FROM staging.orders LIMIT 5",
        "SELECT '-- DROP TABLE prod.orders' AS note",
        "UNDROP TABLE prod.orders",
        "MERGE INTO staging.t t USING staging.s s ON t.id = s.id WHEN MATCHED THEN UPDATE SET x = 1",
    ],
)
def test_safe_messy_sql_is_allowed(policy, sql):
    verdict = evaluate(sql, policy=policy)
    assert verdict.decision == "allow", (sql, verdict.summary)


@pytest.mark.parametrize(
    ("command", "rule_id"),
    [
        ('snowsql -q "DROP TABLE prod.analytics.orders"', "WG001"),
        ("snowsql -q 'DROP TABLE prod.analytics.orders'", "WG001"),
        ('snowsql -Q "DROP TABLE prod.orders"', "WG001"),
        ('snowsql --query "DROP TABLE prod.orders"', "WG001"),
        ("snowsql -q \"SELECT 1;\nDROP TABLE prod.analytics.orders;\"", "WG001"),
        ('databricks sql -e "DROP TABLE prod.analytics.orders"', "WG001"),
        ('databricks sql --execute "TRUNCATE TABLE analytics_prod.marts.fct_orders"', "WG001"),
        ("dbt run --target prod --full-refresh", "WG003"),
        ("dbt build -t production -f", "WG003"),
        ("dbt run -f --target prod", "WG003"),
        ("dbt run --full-refresh=true --target prod", "WG003"),
        ("python -c \"con.execute('DROP TABLE prod.analytics.orders')\"", "WG001"),
        ('python3 -c "session.sql(\\"DROP TABLE prod.orders\\").collect()"', "WG001"),
        ("bash -lc \"snowsql -q 'DROP TABLE prod.orders'\"", "WG001"),
        ("poetry run dbt build --full-refresh --target production", "WG003"),
        ("spark-sql -e 'DROP TABLE prod.orders'", "WG001"),
    ],
)
def test_destructive_shell_and_dbt_is_caught(policy, command, rule_id):
    verdict = evaluate(command, policy=policy)
    assert verdict.decision in {"block", "ask"}, command
    assert verdict.decision == "block"
    assert verdict.primary is not None
    assert verdict.primary.rule_id == rule_id


@pytest.mark.parametrize(
    "command",
    [
        "echo dbt run --full-refresh --target prod",
        "echo 'dbt run --full-refresh --target prod'",
        "dbt run --favor-state --target dev",
        "dbt test --target prod",
        "dbt run --select full_refresh_orders --target dev",
        "dbt compile --target prod",
        "dbt docs generate --target prod",
        "dbt ls --target prod",
        "python -c \"print('hello')\"",
        'snow sql -q "SELECT current_timestamp()"',
        'databricks sql -e "SELECT * FROM prod.orders LIMIT 5"',
    ],
)
def test_safe_shell_and_dbt_is_allowed(policy, command):
    verdict = evaluate(command, policy=policy)
    assert verdict.decision == "allow", (command, verdict.summary)


def test_dbt_short_f_is_full_refresh(policy):
    extraction = extract_from_text("dbt build -t production -f")
    assert extraction.dbt_invocations
    assert extraction.dbt_invocations[0].full_refresh is True
    assert extraction.dbt_invocations[0].target == "production"
    assert evaluate("dbt build -t production -f", policy=policy).primary.rule_id == "WG003"


def test_dbt_favor_state_is_not_full_refresh(policy):
    extraction = extract_from_text("dbt run --favor-state --target dev")
    assert extraction.dbt_invocations
    assert extraction.dbt_invocations[0].full_refresh is False
    assert evaluate("dbt run --favor-state --target dev", policy=policy).decision == "allow"


def test_dbt_f_as_select_value_is_not_full_refresh(policy):
    for command in (
        "dbt run -s -f",
        "dbt run --select -f --target dev",
        "dbt run --exclude -f --target dev",
        "dbt run --vars -f --target dev",
        "dbt run --select=-f --target dev",
    ):
        extraction = extract_from_text(command)
        assert extraction.dbt_invocations, command
        assert extraction.dbt_invocations[0].full_refresh is False, command
        assert evaluate(command, policy=policy).decision == "allow", command


def test_jinja_same_line_drop_parses_as_drop():
    sql = "{{ config(materialized='table') }} DROP TABLE prod.orders"
    assert looks_like_sql(sql)
    masked = mask_jinja(sql)
    assert "DROP TABLE" in masked
    assert "{{" not in masked
    statements = parse_sql(sql, DIALECTS)
    assert [type(stmt).__name__ for stmt in statements] == ["Drop"]


def test_hook_write_of_jinja_drop_is_blocked(policy):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {
            "file_path": "/repo/models/danger.sql",
            "contents": "{{ config(materialized='table') }} DROP TABLE prod.orders",
        },
    }
    verdict = evaluate_hook(payload, policy=policy)
    assert verdict.decision == "block"
    assert verdict.primary.rule_id == "WG001"


def test_hook_write_of_ordinary_incremental_model_is_allowed(policy):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {
            "file_path": "/repo/models/orders.sql",
            "contents": (
                "{{ config(materialized='incremental', unique_key='id') }}\n"
                "SELECT id, status FROM {{ ref('stg_orders') }}\n"
                "{% if is_incremental() %}\n"
                "WHERE updated_at > (SELECT MAX(updated_at) FROM {{ this }})\n"
                "{% endif %}"
            ),
        },
    }
    verdict = evaluate_hook(payload, policy=policy)
    assert verdict.decision == "allow"


def test_jinja_comment_with_drop_string_is_allowed(policy):
    verdict = evaluate("{# 'DROP TABLE prod.orders' #} SELECT 1", policy=policy)
    assert verdict.decision == "allow"


def test_undrop_does_not_crash(policy):
    verdict = evaluate("UNDROP TABLE prod.orders", policy=policy)
    assert verdict.decision == "allow"
    assert verdict.findings == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT '{{' AS a; DROP TABLE prod.orders; SELECT '}}' AS b",
        "SELECT 1 /* {{ */; DROP TABLE prod.orders; /* }} */",
        "SELECT '{%' AS a; DROP TABLE prod.orders; SELECT '%}' AS b",
        "SELECT '{#' AS a; TRUNCATE TABLE prod.fct_orders; SELECT '#}' AS b",
        "SELECT $$ {{ $$; DROP TABLE prod.orders; SELECT $$ }} $$",
        "-- {{\nDROP TABLE prod.orders\n-- }}",
        'SELECT "{{" AS a; DROP TABLE prod.orders; SELECT "}}" AS b',
        "SELECT 1 /* {% */; DROP TABLE prod.orders; /* %} */",
        "SELECT 1 /* {# */; DROP TABLE prod.orders; /* #} */",
        "{{ config(pre_hook='DROP TABLE prod.orders') }} SELECT 1",
        "{{ config(pre_hook='DROP TABLE prod.orders', post_hook='TRUNCATE TABLE prod.fct_orders') }}",
        "{% do run_query('DROP TABLE prod.orders') %}",
        "{{ run_query('TRUNCATE TABLE prod.fct_orders') }}",
        r"SELECT 'a\'; SELECT '{{' AS a; DROP TABLE prod.orders; SELECT '}}' AS b; SELECT 'b\'",
        r"SELECT 'a\'; SELECT '{%' AS a; DROP TABLE prod.orders; SELECT '%}' AS b; SELECT 'b\'",
        r"SELECT 'a\'; SELECT '{#' AS a; TRUNCATE TABLE prod.fct_orders; SELECT '#}' AS b; SELECT 'b\'",
    ],
)
def test_destructive_sql_survives_fake_or_inner_jinja(policy, sql):
    verdict = evaluate(sql, policy=policy)
    assert verdict.decision == "block", (sql, verdict.summary)
    assert verdict.primary is not None
    assert verdict.primary.rule_id == "WG001"
