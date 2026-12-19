"""Load and normalize warehouse-guard YAML policy."""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from warehouse_guard.models import Decision

RULE_IDS: dict[str, str] = {
    "drop_truncate": "WG001",
    "unbounded_delete_update": "WG002",
    "dbt_full_refresh": "WG003",
    "dbt_protected_target": "WG004",
    "protected_write": "WG005",
    "unbounded_select_star": "WG006",
    "unparsed_sql": "WG007",
}

RULE_NAMES: dict[str, str] = {
    "WG001": "drop_truncate",
    "WG002": "unbounded_delete_update",
    "WG003": "dbt_full_refresh",
    "WG004": "dbt_protected_target",
    "WG005": "protected_write",
    "WG006": "unbounded_select_star",
    "WG007": "unparsed_sql",
}

VALID_DECISIONS = {"allow", "ask", "block"}
POLICY_FILENAMES = ("warehouse-guard.yaml", "warehouse-guard.yml")


@dataclass
class Policy:
    version: int = 1
    mode: str = "enforce"
    audit_log: str = ".warehouse-guard/audit.jsonl"
    dialects: list[str] = field(
        default_factory=lambda: ["snowflake", "databricks", "spark", "postgres"]
    )
    protected_catalogs: list[str] = field(default_factory=list)
    protected_schemas: list[str] = field(default_factory=list)
    protected_dbt_targets: list[str] = field(default_factory=list)
    large_tables: list[str] = field(default_factory=list)
    rules: dict[str, Decision] = field(default_factory=dict)
    treat_tautological_where_as_unbounded: bool = True
    flag_unqualified_select_star: bool = False
    unparsed_sql: Decision = "ask"
    source_path: str | None = None

    @property
    def dry_run(self) -> bool:
        return self.mode in {"dry-run", "dry_run", "audit"}

    def severity(self, rule_name: str) -> Decision:
        if rule_name == "unparsed_sql":
            return self.unparsed_sql
        value = self.rules.get(rule_name, "block")
        return value if value in VALID_DECISIONS else "block"


def default_policy_text() -> str:
    return resources.files("warehouse_guard").joinpath("data/default_policy.yaml").read_text(
        encoding="utf-8"
    )


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value]
    raise ValueError(f"Expected a string or list of strings, got {type(value).__name__}")


def _as_decision(value: Any, fallback: Decision) -> Decision:
    if value is None:
        return fallback
    text = str(value).strip().lower()
    if text not in VALID_DECISIONS:
        raise ValueError(f"Invalid decision {value!r}; expected block, ask, or allow")
    return text  # type: ignore[return-value]


def policy_from_mapping(data: dict[str, Any] | None, source_path: str | None = None) -> Policy:
    raw = data or {}
    protected = raw.get("protected") or {}
    rules_in = raw.get("rules") or {}
    defaults = policy_from_mapping.__defaults_cache  # type: ignore[attr-defined]

    rules: dict[str, Decision] = dict(defaults.rules)
    for name, value in rules_in.items():
        if name not in RULE_IDS and name != "unparsed_sql":
            raise ValueError(f"Unknown rule {name!r}")
        rules[name] = _as_decision(value, rules.get(name, "block"))

    unparsed = raw.get("unparsed_sql", rules.get("unparsed_sql", defaults.unparsed_sql))
    mode = str(raw.get("mode", defaults.mode)).strip().lower()
    if mode not in {"enforce", "dry-run", "dry_run", "audit"}:
        raise ValueError(f"Invalid mode {mode!r}; expected enforce or dry-run")

    return Policy(
        version=int(raw.get("version", defaults.version)),
        mode="dry-run" if mode in {"dry-run", "dry_run", "audit"} else "enforce",
        audit_log=str(raw.get("audit_log", defaults.audit_log)),
        dialects=_as_str_list(raw.get("dialects", defaults.dialects)) or list(defaults.dialects),
        protected_catalogs=[
            item.lower()
            for item in _as_str_list(protected.get("catalogs", defaults.protected_catalogs))
        ],
        protected_schemas=[
            item.lower()
            for item in _as_str_list(protected.get("schemas", defaults.protected_schemas))
        ],
        protected_dbt_targets=[
            item.lower()
            for item in _as_str_list(protected.get("dbt_targets", defaults.protected_dbt_targets))
        ],
        large_tables=[item.lower() for item in _as_str_list(protected.get("large_tables", []))],
        rules=rules,
        treat_tautological_where_as_unbounded=bool(
            raw.get(
                "treat_tautological_where_as_unbounded",
                defaults.treat_tautological_where_as_unbounded,
            )
        ),
        flag_unqualified_select_star=bool(
            raw.get("flag_unqualified_select_star", defaults.flag_unqualified_select_star)
        ),
        unparsed_sql=_as_decision(unparsed, defaults.unparsed_sql),
        source_path=source_path,
    )


def _load_default_policy() -> Policy:
    data = yaml.safe_load(default_policy_text()) or {}
    # Seed cache with a first-pass object that does not recurse through defaults.
    seed = Policy(
        protected_catalogs=["prod", "analytics_prod", "production"],
        protected_schemas=["prod", "analytics_prod", "production"],
        protected_dbt_targets=["prod", "production"],
        rules={
            "drop_truncate": "block",
            "unbounded_delete_update": "block",
            "dbt_full_refresh": "block",
            "dbt_protected_target": "ask",
            "protected_write": "block",
            "unbounded_select_star": "ask",
        },
        unparsed_sql="ask",
    )
    policy_from_mapping.__defaults_cache = seed  # type: ignore[attr-defined]
    return policy_from_mapping(data, source_path=None)


policy_from_mapping.__defaults_cache = _load_default_policy()  # type: ignore[attr-defined]


def find_policy_file(start: Path | None = None) -> Path | None:
    directory = (start or Path.cwd()).resolve()
    for candidate_dir in [directory, *directory.parents]:
        for name in POLICY_FILENAMES:
            path = candidate_dir / name
            if path.is_file():
                return path
    return None


def load_policy(path: str | Path | None = None, search_from: Path | None = None) -> Policy:
    if path is not None:
        policy_path = Path(path)
        if not policy_path.is_file():
            raise FileNotFoundError(f"Policy file not found: {policy_path}")
        data = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError("Policy YAML must be a mapping")
        return policy_from_mapping(data, source_path=str(policy_path))

    found = find_policy_file(search_from)
    if found is None:
        return _load_default_policy()
    data = yaml.safe_load(found.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("Policy YAML must be a mapping")
    return policy_from_mapping(data, source_path=str(found))
