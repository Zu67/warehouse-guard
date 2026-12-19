"""Walk sqlglot ASTs and emit rule findings."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.errors import ParseError

from warehouse_guard.jinja import contains_jinja
from warehouse_guard.models import Finding
from warehouse_guard.parse_sql import parse_sql
from warehouse_guard.policy import RULE_IDS, Policy
from warehouse_guard.sqltext import normalize_ident, strip_sql_comments

WRITE_EXPRESSIONS = (
    exp.Insert,
    exp.Merge,
    exp.Create,
    exp.Alter,
    exp.Copy,
    exp.Delete,
    exp.Update,
    exp.Drop,
    exp.TruncateTable,
)

DESTRUCTIVE_FALLBACK_RE = re.compile(
    r"\b(DROP|TRUNCATE|DELETE|UPDATE|INSERT|MERGE|ALTER|CREATE|REPLACE|GRANT|REVOKE)\b",
    re.IGNORECASE,
)
EXECUTE_IMMEDIATE_RE = re.compile(
    r"EXECUTE\s+IMMEDIATE\s+('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")",
    re.IGNORECASE | re.DOTALL,
)
DROP_CATALOG_RE = re.compile(r"\bDROP\s+(CATALOG|DATABASE|SCHEMA)\s+([^\s;]+)", re.IGNORECASE)


@dataclass(frozen=True)
class TableRef:
    catalog: str
    schema: str
    name: str

    @property
    def parts(self) -> list[str]:
        return [part for part in (self.catalog, self.schema, self.name) if part]

    @property
    def dotted(self) -> str:
        return ".".join(self.parts) if self.parts else "<unknown>"

    @property
    def qualified(self) -> bool:
        return bool(self.catalog or self.schema)


def _pattern_match(value: str, pattern: str) -> bool:
    value = value.lower()
    pattern = pattern.lower()
    if pattern.endswith(".*"):
        prefix = pattern[:-2]
        return value == prefix or value.startswith(prefix + ".")
    if pattern.endswith("*"):
        return value.startswith(pattern[:-1])
    return value == pattern


def is_protected_name(name: str, policy: Policy) -> bool:
    ident = normalize_ident(name)
    if not ident:
        return False
    for pattern in [*policy.protected_catalogs, *policy.protected_schemas]:
        if _pattern_match(ident, pattern):
            return True
        if "." in pattern and ident == pattern.split(".", 1)[0]:
            return True
    return False


def is_protected_table(table: TableRef, policy: Policy) -> bool:
    dotted = table.dotted.lower()
    for pattern in [*policy.protected_catalogs, *policy.protected_schemas, *policy.large_tables]:
        if _pattern_match(dotted, pattern) or _pattern_match(table.name, pattern):
            if pattern in policy.large_tables or "." in pattern or pattern.endswith("*"):
                return True
    if table.catalog and is_protected_name(table.catalog, policy):
        return True
    if table.schema and is_protected_name(table.schema, policy):
        return True
    # Two-part names are often schema.table; one-part DROP DATABASE prod lands in name.
    if not table.catalog and not table.schema and is_protected_name(table.name, policy):
        return True
    for large in policy.large_tables:
        if dotted == large or dotted.endswith("." + large) or table.name == large:
            return True
    return False


def table_from_expr(node: exp.Expression | None) -> TableRef | None:
    if node is None:
        return None
    if isinstance(node, exp.Table):
        return TableRef(
            catalog=normalize_ident(node.catalog),
            schema=normalize_ident(node.db),
            name=normalize_ident(node.name),
        )
    if isinstance(node, exp.Schema):
        return table_from_expr(node.this)
    if isinstance(node, exp.Dot):
        parts = [normalize_ident(part.name if hasattr(part, "name") else str(part)) for part in node.flatten()]
        parts = [part for part in parts if part]
        if len(parts) >= 3:
            return TableRef(parts[-3], parts[-2], parts[-1])
        if len(parts) == 2:
            return TableRef("", parts[0], parts[1])
        if len(parts) == 1:
            return TableRef("", "", parts[0])
    if hasattr(node, "this"):
        return table_from_expr(node.this)
    return None


def tables_in(node: exp.Expression) -> list[TableRef]:
    found: list[TableRef] = []
    seen: set[tuple[str, str, str]] = set()
    for table in node.find_all(exp.Table):
        ref = table_from_expr(table)
        if ref is None:
            continue
        key = (ref.catalog, ref.schema, ref.name)
        if key in seen:
            continue
        seen.add(key)
        found.append(ref)
    direct = table_from_expr(node)
    if direct is not None:
        key = (direct.catalog, direct.schema, direct.name)
        if key not in seen:
            found.append(direct)
    return found


def _finding(policy: Policy, rule_name: str, reason: str, suggestion: str, **evidence: object) -> Finding | None:
    decision = policy.severity(rule_name)
    if decision == "allow":
        return None
    return Finding(
        rule_id=RULE_IDS[rule_name],
        rule_name=rule_name,
        decision=decision,
        reason=reason,
        suggestion=suggestion,
        evidence={key: value for key, value in evidence.items() if value is not None},
    )


def _expr_is_tautology(node: exp.Expression | None) -> bool:
    if node is None:
        return False
    if isinstance(node, exp.Where):
        node = node.this
    if node is None:
        return False
    if isinstance(node, exp.Boolean) and bool(node.this) is True:
        return True
    if isinstance(node, exp.EQ):
        left, right = node.left, node.right
        if isinstance(left, exp.Literal) and isinstance(right, exp.Literal) and left.this == right.this:
            return True
    try:
        sql = node.sql().strip().lower()
    except Exception:
        return False
    return sql in {"true", "1=1", "1 = 1", "'1'='1'"}


def _where_is_tautology(where: exp.Where | None) -> bool:
    return _expr_is_tautology(where)


def _is_unbounded_mutation(node: exp.Delete | exp.Update, policy: Policy) -> bool:
    where = node.args.get("where")
    if where is None:
        return True
    if policy.treat_tautological_where_as_unbounded and _where_is_tautology(where):
        return True
    return False


def _statement_sql(statement: exp.Expression, fallback: str) -> str:
    try:
        return statement.sql()
    except Exception:
        return fallback


def _select_projects_star(select: exp.Select) -> bool:
    for expression in select.expressions:
        if isinstance(expression, exp.Star):
            return True
        if isinstance(expression, exp.Column) and isinstance(expression.this, exp.Star):
            return True
    return False


def _select_has_limit(select: exp.Select) -> bool:
    return select.args.get("limit") is not None or select.args.get("fetch") is not None


def _arg(node: exp.Expression, *names: str) -> object:
    for name in names:
        value = node.args.get(name)
        if value is not None:
            return value
    return None


def _cte_names(statement: exp.Expression) -> set[str]:
    names: set[str] = set()
    with_clause = _arg(statement, "with", "with_")
    if with_clause is None:
        return names
    for cte in with_clause.expressions:
        alias = cte.alias_or_name
        if alias:
            names.add(normalize_ident(alias))
    return names


def _real_tables(select: exp.Select, cte_names: set[str]) -> list[TableRef]:
    tables: list[TableRef] = []
    from_clause = _arg(select, "from", "from_")
    sources: list[exp.Expression] = []
    if from_clause is not None:
        sources.append(from_clause.this)
    for join in select.args.get("joins") or []:
        sources.append(join.this)
    for source in sources:
        ref = table_from_expr(source)
        if ref is None:
            continue
        if not ref.qualified and ref.name in cte_names:
            continue
        tables.append(ref)
    return tables


def _drop_targets(node: exp.Drop) -> list[TableRef]:
    targets: list[TableRef] = []
    for table in node.args.get("tables") or []:
        ref = table_from_expr(table)
        if ref:
            targets.append(ref)
    direct = table_from_expr(node.this)
    if direct:
        targets.append(direct)
    return targets


def _protected_label(tables: list[TableRef], policy: Policy) -> str | None:
    protected = [table.dotted for table in tables if is_protected_table(table, policy)]
    if not protected:
        return None
    return ", ".join(protected)


def analyze_statement(statement: exp.Expression, sql: str, policy: Policy) -> list[Finding]:
    findings: list[Finding] = []

    if isinstance(statement, exp.Drop):
        targets = _drop_targets(statement)
        kind = (statement.args.get("kind") or "OBJECT").upper()
        protected = _protected_label(targets, policy)
        names = ", ".join(table.dotted for table in targets) or kind
        reason = f"DROP {kind} is blocked ({names})."
        if protected:
            reason = f"DROP {kind} targets protected production objects: {protected}."
        finding = _finding(
            policy,
            "drop_truncate",
            reason,
            "Clone or snapshot the object first, and run destructive DDL only in a non-prod catalog after review.",
            sql=sql,
            targets=[table.dotted for table in targets],
            protected=protected,
        )
        if finding:
            findings.append(finding)

    elif isinstance(statement, exp.TruncateTable):
        targets = tables_in(statement)
        protected = _protected_label(targets, policy)
        names = ", ".join(table.dotted for table in targets) or "table"
        reason = f"TRUNCATE is blocked ({names})."
        if protected:
            reason = f"TRUNCATE targets protected production objects: {protected}."
        finding = _finding(
            policy,
            "drop_truncate",
            reason,
            "Delete a bounded subset with WHERE in a non-prod clone, or rebuild with dbt in a dev target.",
            sql=sql,
            targets=[table.dotted for table in targets],
            protected=protected,
        )
        if finding:
            findings.append(finding)

    elif isinstance(statement, (exp.Delete, exp.Update)):
        targets = []
        direct = table_from_expr(statement.this)
        if direct:
            targets.append(direct)
        verb = "DELETE" if isinstance(statement, exp.Delete) else "UPDATE"
        if _is_unbounded_mutation(statement, policy):
            names = ", ".join(table.dotted for table in targets) or "table"
            finding = _finding(
                policy,
                "unbounded_delete_update",
                f"{verb} without a restrictive WHERE clause would rewrite every row in {names}.",
                (
                    f"Add a selective WHERE clause, preview with SELECT COUNT(*), "
                    f"and run the {verb} against a non-prod clone first."
                ),
                sql=sql,
                targets=[table.dotted for table in targets],
            )
            if finding:
                findings.append(finding)
        protected = _protected_label(targets, policy)
        if protected:
            finding = _finding(
                policy,
                "protected_write",
                f"{verb} writes to protected production objects: {protected}.",
                "Apply the change in a dev catalog (for example analytics_dev) and promote through reviewed CI.",
                sql=sql,
                targets=[table.dotted for table in targets],
            )
            if finding:
                findings.append(finding)

    elif isinstance(statement, exp.Merge):
        target = table_from_expr(statement.this)
        targets = [target] if target else tables_in(statement)[:1]
        names = ", ".join(table.dotted for table in targets) or "table"
        on = statement.args.get("on")
        if on is None or (
            policy.treat_tautological_where_as_unbounded and _expr_is_tautology(on)
        ):
            finding = _finding(
                policy,
                "unbounded_delete_update",
                f"MERGE without a restrictive ON clause would rewrite every row in {names}.",
                "Merge on a real business key, preview with SELECT, and run against a non-prod clone first.",
                sql=sql,
                targets=[table.dotted for table in targets],
            )
            if finding:
                findings.append(finding)
        protected = _protected_label(targets, policy)
        if protected:
            finding = _finding(
                policy,
                "protected_write",
                f"MERGE targets protected production objects: {protected}.",
                "Write to a development catalog or schema, then promote with a reviewed deployment job.",
                sql=sql,
                targets=[table.dotted for table in targets],
                verb="MERGE",
            )
            if finding:
                findings.append(finding)

    elif isinstance(statement, (exp.Insert, exp.Create, exp.Alter, exp.Copy)):
        target = table_from_expr(statement.this)
        targets = [target] if target else tables_in(statement)[:1]
        protected = _protected_label(targets, policy)
        verb = statement.key.upper()
        if isinstance(statement, exp.Create) and statement.args.get("replace"):
            verb = "CREATE OR REPLACE"
        if protected:
            finding = _finding(
                policy,
                "protected_write",
                f"{verb} targets protected production objects: {protected}.",
                "Write to a development catalog or schema, then promote with a reviewed deployment job.",
                sql=sql,
                targets=[table.dotted for table in targets],
                verb=verb,
            )
            if finding:
                findings.append(finding)

    if isinstance(statement, exp.Command):
        findings.extend(_analyze_command(statement, sql, policy))

    cte_names = _cte_names(statement)
    for select in statement.find_all(exp.Select):
        if not _select_projects_star(select) or _select_has_limit(select):
            continue
        tables = _real_tables(select, cte_names)
        flagged = [
            table
            for table in tables
            if is_protected_table(table, policy)
            or (policy.flag_unqualified_select_star and not table.qualified)
        ]
        if not flagged:
            continue
        names = ", ".join(table.dotted for table in flagged)
        finding = _finding(
            policy,
            "unbounded_select_star",
            f"Unbounded SELECT * without LIMIT on large or production tables: {names}.",
            "Select explicit columns and add LIMIT (or a tight partition filter) before scanning prod tables.",
            sql=sql,
            targets=[table.dotted for table in flagged],
        )
        if finding:
            findings.append(finding)

    return findings


def _unquote_sql_string(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {"'", '"'}:
        body = token[1:-1]
        if token[0] == "'":
            return body.replace("''", "'")
        return body.replace('""', '"')
    return token


def _analyze_command(statement: exp.Command, sql: str, policy: Policy) -> list[Finding]:
    findings: list[Finding] = []
    text = strip_sql_comments(_statement_sql(statement, sql))
    match = EXECUTE_IMMEDIATE_RE.search(text)
    if match:
        inner = _unquote_sql_string(match.group(1))
        findings.extend(analyze_sql(inner, policy, dialect_hint=None))
        return findings

    drop_match = DROP_CATALOG_RE.search(text)
    if drop_match:
        kind, raw_name = drop_match.group(1), drop_match.group(2)
        name = normalize_ident(raw_name.split(".")[0])
        protected = is_protected_name(name, policy)
        reason = f"DROP {kind.upper()} is blocked ({raw_name})."
        if protected:
            reason = f"DROP {kind.upper()} targets protected production objects: {raw_name}."
        finding = _finding(
            policy,
            "drop_truncate",
            reason,
            "Do not drop catalogs or schemas from an agent session; use a reviewed migration.",
            sql=sql,
            targets=[raw_name],
        )
        if finding:
            findings.append(finding)
        return findings

    if DESTRUCTIVE_FALLBACK_RE.search(text):
        finding = _finding(
            policy,
            "unparsed_sql",
            "sqlglot parsed this statement as a generic command with destructive keywords.",
            "Rewrite the statement as standard SQL, or run it through a reviewed change ticket.",
            sql=sql,
        )
        if finding:
            findings.append(finding)
    return findings


def analyze_sql(sql: str, policy: Policy, dialect_hint: str | None = None) -> list[Finding]:
    findings: list[Finding] = []
    try:
        statements = parse_sql(sql, policy.dialects, dialect_hint=dialect_hint)
    except ParseError:
        stripped = strip_sql_comments(sql)
        jinja = contains_jinja(sql)
        if jinja and not DESTRUCTIVE_FALLBACK_RE.search(stripped):
            return findings
        if DESTRUCTIVE_FALLBACK_RE.search(stripped) or looks_destructive_select(stripped):
            finding = _finding(
                policy,
                "unparsed_sql",
                "Warehouse SQL could not be parsed, and the text contains write or DDL keywords.",
                "Simplify the statement so it can be parsed, or have a human review it before running.",
                sql=sql,
            )
            if finding:
                findings.append(finding)
        elif policy.unparsed_sql != "allow":
            finding = _finding(
                policy,
                "unparsed_sql",
                "Warehouse SQL could not be parsed by sqlglot, so warehouse-guard is failing closed.",
                "Re-run with simpler SQL, or ask a human to confirm the statement.",
                sql=sql,
            )
            if finding:
                findings.append(finding)
        return findings

    useful_types = (*WRITE_EXPRESSIONS, exp.Select, exp.Union, exp.Command)
    if statements and not any(isinstance(stmt, useful_types) for stmt in statements):
        stripped = strip_sql_comments(sql)
        if DESTRUCTIVE_FALLBACK_RE.search(stripped):
            finding = _finding(
                policy,
                "unparsed_sql",
                "Warehouse SQL could not be parsed, and the text contains write or DDL keywords.",
                "Simplify the statement so it can be parsed, or have a human review it before running.",
                sql=sql,
            )
            if finding:
                findings.append(finding)
            return findings

    for statement in statements:
        statement_sql = _statement_sql(statement, sql)
        findings.extend(analyze_statement(statement, statement_sql, policy))
    return findings


def looks_destructive_select(sql: str) -> bool:
    return bool(re.search(r"\bSELECT\s+\*", sql, re.IGNORECASE))
