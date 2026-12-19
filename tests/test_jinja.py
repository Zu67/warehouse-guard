from __future__ import annotations

from warehouse_guard.jinja import contains_jinja, mask_jinja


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
