import type {
  CheckVerdict,
  DiagnosticDraft,
  GuardDecision,
  GuardDiagnostic,
  GuardSeverity,
  ScanResult,
} from "./types";

export function decisionToSeverity(decision: GuardDecision | string | undefined): GuardSeverity {
  if (decision === "block") {
    return "error";
  }
  if (decision === "ask") {
    return "warning";
  }
  return "info";
}

export function isScanResult(value: unknown): value is ScanResult {
  return Boolean(value && typeof value === "object" && Array.isArray((value as ScanResult).files));
}

export function isCheckVerdict(value: unknown): value is CheckVerdict {
  if (!value || typeof value !== "object") {
    return false;
  }
  const record = value as CheckVerdict;
  return typeof record.decision === "string" && Array.isArray(record.findings);
}

function rangeToDraft(
  diagnostic: GuardDiagnostic,
  fallbackEndColumn = 2,
): Pick<DiagnosticDraft, "startLine" | "startColumn" | "endLine" | "endColumn"> {
  const start = diagnostic.range?.start;
  const end = diagnostic.range?.end;
  const startLine = Math.max(1, start?.line ?? 1);
  const startColumn = Math.max(1, start?.column ?? 1);
  const endLine = Math.max(startLine, end?.line ?? startLine);
  const rawEndColumn = end?.column ?? (startLine === endLine ? startColumn + fallbackEndColumn : 1);
  const endColumn =
    startLine === endLine ? Math.max(startColumn + 1, rawEndColumn) : Math.max(1, rawEndColumn);
  return { startLine, startColumn, endLine, endColumn };
}

export function diagnosticToDraft(diagnostic: GuardDiagnostic): DiagnosticDraft {
  const decision = diagnostic.decision ?? "ask";
  const messageParts = [`${diagnostic.rule_id}: ${diagnostic.message}`];
  if (diagnostic.suggestion) {
    messageParts.push(`Suggested alternative: ${diagnostic.suggestion}`);
  }
  return {
    message: messageParts.join(" "),
    severity: diagnostic.severity || decisionToSeverity(decision),
    ruleId: diagnostic.rule_id,
    ruleName: diagnostic.rule_name,
    decision,
    suggestion: diagnostic.suggestion ?? undefined,
    source: "warehouse-guard",
    ...rangeToDraft(diagnostic),
  };
}

export function verdictToScanResult(verdict: CheckVerdict, path: string): ScanResult {
  const findings = verdict.findings?.length
    ? verdict.findings
    : verdict.decision && verdict.decision !== "allow"
      ? [
          {
            rule_id: verdict.rule_id ?? "WG000",
            rule_name: "",
            decision: verdict.decision,
            reason: verdict.reason ?? verdict.summary ?? "warehouse-guard finding",
            suggestion: verdict.suggestion ?? undefined,
          },
        ]
      : [];
  return {
    version: 1,
    tool: "warehouse-guard",
    files: [
      {
        path,
        language: "sql",
        diagnostics: findings
          .filter((finding) => finding.decision && finding.decision !== "allow")
          .map((finding) => {
            const decision = finding.decision ?? "ask";
            return {
              rule_id: finding.rule_id ?? "WG000",
              rule_name: finding.rule_name ?? "",
              decision,
              severity: decisionToSeverity(decision),
              message: finding.reason ?? verdict.summary ?? "warehouse-guard finding",
              suggestion: finding.suggestion ?? verdict.suggestion,
              range: {
                start: { line: 1, column: 1 },
                end: { line: 1, column: 2 },
              },
            };
          }),
      },
    ],
  };
}

export function parseCliJson(stdout: string, fallbackPath: string): ScanResult {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("warehouse-guard produced empty output");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    const start = trimmed.indexOf("{");
    const end = trimmed.lastIndexOf("}");
    if (start >= 0 && end > start) {
      parsed = JSON.parse(trimmed.slice(start, end + 1));
    } else {
      throw new Error("warehouse-guard output was not JSON");
    }
  }
  if (isScanResult(parsed)) {
    return parsed;
  }
  if (isCheckVerdict(parsed)) {
    return verdictToScanResult(parsed, fallbackPath);
  }
  throw new Error("warehouse-guard JSON did not contain scan files or a check verdict");
}

export function draftsForPath(result: ScanResult, path: string): DiagnosticDraft[] {
  const drafts: DiagnosticDraft[] = [];
  const matching = result.files.filter((file) => pathsMatch(file.path, path));
  const files = matching.length > 0 ? matching : result.files.length === 1 ? result.files : [];
  for (const file of files) {
    for (const diagnostic of file.diagnostics) {
      drafts.push(diagnosticToDraft(diagnostic));
    }
  }
  return drafts;
}

function fallbackName(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] ?? path;
}

function pathsMatch(left: string, right: string): boolean {
  const normalize = (value: string) => value.replace(/\\/g, "/").toLowerCase();
  return normalize(left) === normalize(right) || fallbackName(left) === fallbackName(right);
}

export function countBySeverity(drafts: DiagnosticDraft[]): { errors: number; warnings: number } {
  let errors = 0;
  let warnings = 0;
  for (const draft of drafts) {
    if (draft.severity === "error" || draft.decision === "block") {
      errors += 1;
    } else if (draft.severity === "warning" || draft.decision === "ask") {
      warnings += 1;
    }
  }
  return { errors, warnings };
}

export function languageFromPath(
  fileName: string,
  languageId?: string,
): "sql" | "python" | undefined {
  const id = (languageId ?? "").toLowerCase();
  if (id === "python") {
    return "python";
  }
  if (id === "sql" || id === "jinja-sql" || id === "sql-bigquery" || id === "snowflake-sql") {
    return "sql";
  }
  const lower = fileName.toLowerCase();
  if (lower.endsWith(".py") || lower.endsWith(".pyw")) {
    return "python";
  }
  if (
    lower.endsWith(".sql") ||
    lower.endsWith(".ddl") ||
    lower.endsWith(".dml") ||
    lower.endsWith(".sql.jinja") ||
    lower.endsWith(".jinja.sql")
  ) {
    return "sql";
  }
  return undefined;
}

export function fileTypeEnabled(
  enabledFileTypes: string[],
  language: "sql" | "python" | undefined,
  languageId?: string,
): boolean {
  if (!language) {
    return false;
  }
  const enabled = new Set(enabledFileTypes.map((item) => item.toLowerCase()));
  if (enabled.has(language)) {
    return true;
  }
  if (languageId && enabled.has(languageId.toLowerCase())) {
    return true;
  }
  return false;
}
