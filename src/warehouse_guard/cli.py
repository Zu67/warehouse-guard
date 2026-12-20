"""Command-line interface for warehouse-guard."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from warehouse_guard import __version__
from warehouse_guard.audit import write_audit
from warehouse_guard.engine import evaluate, evaluate_hook
from warehouse_guard.eval_cmd import dumps_report, eval_exit_code, format_eval_report, run_eval
from warehouse_guard.hooks import detect_protocol, dumps_response, format_hook_response, parse_stdin_json
from warehouse_guard.init_cmd import run_init
from warehouse_guard.models import Verdict
from warehouse_guard.policy import load_policy
from warehouse_guard.scan import (
    format_scan_text,
    infer_language,
    policy_search_dir,
    scan_document,
    scan_result,
    worst_decision,
)

EXIT_ALLOW = 0
EXIT_ASK = 10
EXIT_BLOCK = 20
EXIT_ERROR = 2


def _exit_for(verdict: Verdict) -> int:
    decision = verdict.enforced_decision
    if decision == "block":
        return EXIT_BLOCK
    if decision == "ask":
        return EXIT_ASK
    return EXIT_ALLOW


def _print_verdict(verdict: Verdict, fmt: str) -> None:
    if fmt == "json":
        sys.stdout.write(json.dumps(verdict.to_dict(), indent=2) + "\n")
        return
    sys.stdout.write(verdict.summary + "\n")
    for finding in verdict.findings:
        sys.stdout.write(f"  [{finding.rule_id}] {finding.decision}: {finding.reason}\n")
        sys.stdout.write(f"           suggestion: {finding.suggestion}\n")
    if verdict.mode == "dry-run" and verdict.decision != "allow":
        sys.stdout.write(f"dry-run: enforced decision is {verdict.enforced_decision}\n")


def cmd_check(args: argparse.Namespace) -> int:
    try:
        policy = load_policy(args.policy)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"warehouse-guard: {exc}\n")
        return EXIT_ERROR

    raw = ""
    if args.sql:
        raw = args.sql
    elif args.command:
        raw = args.command
    elif not sys.stdin.isatty():
        raw = sys.stdin.read()

    payload = parse_stdin_json(raw) if raw else None
    cwd = args.cwd or (payload or {}).get("cwd") or str(Path.cwd())

    if payload is not None:
        protocol = detect_protocol(payload, explicit=args.protocol)
        verdict = evaluate_hook(payload, policy=policy, cwd=cwd)
        write_audit(policy, verdict, protocol=protocol, payload=payload, cwd=str(cwd) if cwd else None)
        if protocol == "plain" or args.format in {"json", "text"}:
            _print_verdict(verdict, "json" if args.format != "text" else "text")
            return _exit_for(verdict)
        sys.stdout.write(dumps_response(format_hook_response(protocol, verdict, payload)) + "\n")
        return EXIT_ALLOW

    if not raw:
        sys.stderr.write("warehouse-guard check: provide hook JSON on stdin, or --sql / --command\n")
        return EXIT_ERROR

    verdict = evaluate(raw, policy=policy, cwd=cwd)
    write_audit(
        policy,
        verdict,
        protocol="cli",
        payload={"command": raw},
        cwd=str(cwd) if cwd else None,
    )
    _print_verdict(verdict, args.format or "text")
    return _exit_for(verdict)


def cmd_init(args: argparse.Namespace) -> int:
    directory = Path(args.dir)
    sys.stdout.write(run_init(directory, install=args.install, force=args.force))
    return EXIT_ALLOW


def cmd_scan(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd) if args.cwd else Path.cwd()
    try:
        policy = load_policy(args.policy, search_from=cwd)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"warehouse-guard: {exc}\n")
        return EXIT_ERROR

    documents: list[tuple[str, str]] = []
    read_stdin = bool(args.stdin) or (not args.paths and not sys.stdin.isatty())
    if read_stdin:
        raw = sys.stdin.read()
        filename = args.filename or "stdin.sql"
        documents.append((filename, raw))
    for raw_path in args.paths or []:
        path = Path(raw_path)
        if not path.is_file():
            sys.stderr.write(f"warehouse-guard scan: file not found: {path}\n")
            return EXIT_ERROR
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            sys.stderr.write(f"warehouse-guard scan: cannot decode {path} as UTF-8: {exc}\n")
            return EXIT_ERROR
        except OSError as exc:
            sys.stderr.write(f"warehouse-guard scan: {exc}\n")
            return EXIT_ERROR
        documents.append((str(path), text))

    if not documents:
        sys.stderr.write("warehouse-guard scan: provide files, or SQL on stdin with --stdin\n")
        return EXIT_ERROR

    files = []
    for path, text in documents:
        language = args.language or infer_language(path, text=text)
        search_from = policy_search_dir(path, cwd=cwd, explicit_policy=bool(args.policy))
        try:
            file_policy = policy if args.policy else load_policy(search_from=search_from)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"warehouse-guard: {exc}\n")
            return EXIT_ERROR
        files.append(
            scan_document(
                text,
                file_policy,
                path=path,
                language=language,
                cwd=cwd,
            )
        )

    result = scan_result(files, policy=policy)
    fmt = args.format or "json"
    if fmt == "text":
        sys.stdout.write(format_scan_text(result))
    else:
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return _exit_for_decision(worst_decision(files))


def _exit_for_decision(decision: str) -> int:
    if decision == "block":
        return EXIT_BLOCK
    if decision == "ask":
        return EXIT_ASK
    return EXIT_ALLOW


def cmd_eval(args: argparse.Namespace) -> int:
    try:
        policy = load_policy(args.policy) if args.policy else load_policy()
        # Default eval uses the packaged policy so results stay comparable.
        if not args.policy:
            import yaml

            from warehouse_guard.policy import default_policy_text, policy_from_mapping

            policy = policy_from_mapping(yaml.safe_load(default_policy_text()) or {})
        report = run_eval(policy=policy, cases_path=args.cases)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"warehouse-guard: {exc}\n")
        return EXIT_ERROR
    if args.json:
        sys.stdout.write(dumps_report(report))
    else:
        sys.stdout.write(format_eval_report(report))
    return eval_exit_code(report)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="warehouse-guard",
        description="Hook-enforced SQL and CLI guardrails for Databricks, Snowflake, and dbt.",
    )
    parser.add_argument("--version", action="version", version=f"warehouse-guard {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    check = sub.add_parser("check", help="Evaluate hook JSON, SQL, or a shell command")
    check.add_argument("--policy", help="Path to warehouse-guard.yaml")
    check.add_argument("--sql", help="Raw SQL to evaluate")
    check.add_argument("--command", help="Shell command to evaluate")
    check.add_argument("--cwd", help="Working directory for relative SQL files and policy search")
    check.add_argument(
        "--protocol",
        choices=["claude", "cursor", "cursor-shell", "plain"],
        help="Force a hook protocol instead of auto-detecting",
    )
    check.add_argument(
        "--format",
        choices=["text", "json", "hook"],
        default=None,
        help="Output format. Hook JSON on stdin defaults to the detected hook protocol.",
    )
    check.set_defaults(func=cmd_check)

    scan = sub.add_parser(
        "scan",
        help="Scan SQL or Python files and print JSON diagnostics with line/column spans",
    )
    scan.add_argument("paths", nargs="*", help="Files to scan (.sql, .py, dbt SQL)")
    scan.add_argument("--policy", help="Path to warehouse-guard.yaml")
    scan.add_argument("--cwd", help="Working directory for policy search")
    scan.add_argument("--stdin", action="store_true", help="Read one document from stdin")
    scan.add_argument("--filename", help="Path hint for stdin (controls language detection)")
    scan.add_argument(
        "--language",
        choices=["sql", "python"],
        help="Force language instead of inferring from the filename",
    )
    scan.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="Output format (default: json)",
    )
    scan.set_defaults(func=cmd_scan)

    init = sub.add_parser("init", help="Write a starter policy and print hook snippets")
    init.add_argument("--dir", default=".", help="Project directory (default: current)")
    init.add_argument("--install", action="store_true", help="Merge hooks into Claude Code and Cursor config")
    init.add_argument("--force", action="store_true", help="Overwrite an existing warehouse-guard.yaml")
    init.set_defaults(func=cmd_init)

    ev = sub.add_parser("eval", help="Run the bundled zero-credential regression suite")
    ev.add_argument("--policy", help="Optional policy file; defaults to the packaged starter policy")
    ev.add_argument("--cases", help="Optional alternate fixture YAML")
    ev.add_argument("--json", action="store_true", help="Print the report as JSON")
    ev.set_defaults(func=cmd_eval)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
