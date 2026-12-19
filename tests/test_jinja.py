from __future__ import annotations

from warehouse_guard.jinja import contains_jinja, mask_jinja, mask_jinja_variants


def test_mask_config_leaves_drop():
    masked = mask_jinja("{{ config(materialized='table') }} DROP TABLE prod.orders")
    assert "DROP TABLE prod.orders" in masked
    assert "{{" not in masked
    assert "config" not in masked.lower()


def test_mask_ref_becomes_identifier():
    masked = mask_jinja("SELECT id FROM {{ ref('orders') }}")
    assert "_ref_orders" in masked
    assert "{{" not in masked


def test_mask_source_and_this():
    sql = "SELECT * FROM {{ source('raw', 'orders') }} WHERE id > (SELECT MAX(id) FROM {{ this }})"
    masked = mask_jinja(sql)
    assert "_src_raw_orders" in masked
    assert "_this" in masked
    assert "{{" not in masked


def test_mask_if_block_keeps_truncate_and_newlines():
    original = "{% if is_incremental() %}\nTRUNCATE TABLE prod.fct_orders\n{% endif %}"
    masked = mask_jinja(original)
    assert "TRUNCATE TABLE prod.fct_orders" in masked
    assert masked.count("\n") == original.count("\n")
    assert "{%" not in masked


def test_contains_jinja():
    assert contains_jinja("{{ ref('x') }}")
    assert contains_jinja("{% if x %}SELECT 1{% endif %}")
    assert contains_jinja("{# comment #}")
    assert not contains_jinja("SELECT 1")


def test_fake_jinja_in_string_does_not_swallow_drop():
    sql = "SELECT '{{' AS a; DROP TABLE prod.orders; SELECT '}}' AS b"
    masked = mask_jinja(sql)
    assert "DROP TABLE prod.orders" in masked
    assert "SELECT '{{' AS a" in masked


def test_fake_jinja_in_block_comment_does_not_swallow_drop():
    sql = "SELECT 1 /* {{ */; DROP TABLE prod.orders; /* }} */"
    masked = mask_jinja(sql)
    assert "DROP TABLE prod.orders" in masked
    assert "/* {{ */" in masked


def test_fake_jinja_statement_in_string_does_not_swallow_drop():
    sql = "SELECT '{%' AS a; DROP TABLE prod.orders; SELECT '%}' AS b"
    masked = mask_jinja(sql)
    assert "DROP TABLE prod.orders" in masked


def test_fake_jinja_comment_in_string_does_not_swallow_truncate():
    sql = "SELECT '{#' AS a; TRUNCATE TABLE prod.fct_orders; SELECT '#}' AS b"
    masked = mask_jinja(sql)
    assert "TRUNCATE TABLE prod.fct_orders" in masked


def test_fake_jinja_in_dollar_quote_does_not_swallow_drop():
    sql = "SELECT $$ {{ $$; DROP TABLE prod.orders; SELECT $$ }} $$"
    masked = mask_jinja(sql)
    assert "DROP TABLE prod.orders" in masked


def test_fake_jinja_in_line_comment_does_not_swallow_drop():
    sql = "-- {{\nDROP TABLE prod.orders\n-- }}"
    masked = mask_jinja(sql)
    assert "DROP TABLE prod.orders" in masked


def test_double_quoted_fake_jinja_does_not_swallow_drop():
    sql = 'SELECT "{{" AS a; DROP TABLE prod.orders; SELECT "}}" AS b'
    masked = mask_jinja(sql)
    assert "DROP TABLE prod.orders" in masked


def test_config_pre_hook_drop_is_lifted():
    masked = mask_jinja("{{ config(pre_hook='DROP TABLE prod.orders') }} SELECT 1")
    assert "DROP TABLE prod.orders" in masked


def test_do_run_query_drop_is_lifted():
    masked = mask_jinja("{% do run_query('DROP TABLE prod.orders') %}")
    assert "DROP TABLE prod.orders" in masked


def test_run_query_truncate_is_lifted():
    masked = mask_jinja("{{ run_query('TRUNCATE TABLE prod.fct_orders') }}")
    assert "TRUNCATE TABLE prod.fct_orders" in masked


def test_jinja_comment_does_not_lift_drop():
    masked = mask_jinja("{# 'DROP TABLE prod.orders' #} SELECT 1")
    assert "DROP TABLE" not in masked
    assert "SELECT 1" in masked


def test_standard_sql_backslash_quote_keeps_drop_visible():
    sql = r"SELECT 'a\'; SELECT '{{' AS a; DROP TABLE prod.orders; SELECT '}}' AS b; SELECT 'b\'"
    standard = mask_jinja(sql, backslash_escapes=False)
    assert "DROP TABLE prod.orders" in standard
    variants = mask_jinja_variants(sql)
    assert any("DROP TABLE prod.orders" in variant for variant in variants)
    assert len(variants) >= 1
