export type GuardDecision = "allow" | "ask" | "block";
export type GuardSeverity = "error" | "warning" | "info" | "hint";

export interface GuardPosition {
  line: number;
  column: number;
}

export interface GuardRange {
  start: GuardPosition;
  end: GuardPosition;
}

export interface GuardDiagnostic {
  rule_id: string;
  rule_name: string;
  decision: GuardDecision;
  severity: GuardSeverity;
  message: string;
  suggestion?: string | null;
  range: GuardRange;
  evidence?: Record<string, unknown>;
}

export interface ScanFileResult {
  path: string;
  language: string;
  diagnostics: GuardDiagnostic[];
}

export interface ScanResult {
  version: number;
  tool: string;
  tool_version?: string;
  files: ScanFileResult[];
  policy?: string | null;
  error?: string | null;
}

export interface CheckVerdict {
  decision?: GuardDecision;
  enforced_decision?: GuardDecision;
  summary?: string;
  rule_id?: string | null;
  reason?: string;
  suggestion?: string | null;
  findings?: Array<{
    rule_id?: string;
    rule_name?: string;
    decision?: GuardDecision;
    reason?: string;
    suggestion?: string;
    evidence?: Record<string, unknown>;
  }>;
}

export interface DiagnosticDraft {
  message: string;
  severity: GuardSeverity;
  ruleId: string;
  ruleName: string;
  decision: GuardDecision;
  suggestion?: string;
  startLine: number;
  startColumn: number;
  endLine: number;
  endColumn: number;
  source: string;
}

export interface GuardConfig {
  executablePath: string;
  runOnSave: boolean;
  runOnOpen: boolean;
  enabledFileTypes: string[];
  extraArgs: string[];
  policyPath: string;
  enableStatusBar: boolean;
  scanTimeoutMs: number;
  excludeGlobs: string[];
}

export const DEFAULT_CONFIG: GuardConfig = {
  executablePath: "",
  runOnSave: true,
  runOnOpen: true,
  enabledFileTypes: ["sql", "python"],
  extraArgs: [],
  policyPath: "",
  enableStatusBar: true,
  scanTimeoutMs: 15000,
  excludeGlobs: [
    "**/node_modules/**",
    "**/.venv/**",
    "**/venv/**",
    "**/target/**",
    "**/dbt_packages/**",
    "**/.git/**",
  ],
};

export const INSTALL_INSTRUCTIONS = `Install the warehouse-guard CLI, then reload the window.

  pip install warehouse-guard

Or with uv:

  uv pip install warehouse-guard
  uvx warehouse-guard scan --help

The editor extension shells out to that CLI. It does not reimplement the rules.

If the binary is not on PATH, set warehouseGuard.executablePath to the full path
(for example /home/you/.local/bin/warehouse-guard).

Inline squiggles require warehouse-guard 0.1.1 or newer (the scan subcommand).
Older 0.1.0 installs still work for .sql files via check --format json.

Docs: https://github.com/Zu67/warehouse-guard
PyPI: https://pypi.org/project/warehouse-guard/
`;
