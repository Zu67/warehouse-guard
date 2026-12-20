import assert from "node:assert/strict";

import {
  countBySeverity,
  decisionToSeverity,
  diagnosticToDraft,
  draftsForPath,
  fileTypeEnabled,
  languageFromPath,
  parseCliJson,
  verdictToScanResult,
} from "../diagnostics";
import type { ScanResult } from "../types";

const SAMPLE_SCAN: ScanResult = {
  version: 1,
  tool: "warehouse-guard",
  tool_version: "0.1.1",
  files: [
    {
      path: "/repo/models/orders.sql",
      language: "sql",
      diagnostics: [
        {
          rule_id: "WG001",
          rule_name: "drop_truncate",
          decision: "block",
          severity: "error",
          message: "DROP TABLE targets protected production objects: prod.orders.",
          suggestion: "Clone or snapshot the object first.",
          range: {
            start: { line: 12, column: 1 },
            end: { line: 12, column: 28 },
          },
        },
        {
          rule_id: "WG006",
          rule_name: "unbounded_select_star",
          decision: "ask",
          severity: "warning",
          message: "Unbounded SELECT * without LIMIT on large or production tables: prod.orders.",
          range: {
            start: { line: 3, column: 1 },
            end: { line: 3, column: 27 },
          },
        },
      ],
    },
  ],
};

describe("diagnostics mapping", () => {
  it("maps scan JSON to 0-based-ready drafts with suggestion text", () => {
    const drafts = draftsForPath(SAMPLE_SCAN, "/repo/models/orders.sql");
    assert.equal(drafts.length, 2);
    assert.equal(drafts[0].ruleId, "WG001");
    assert.equal(drafts[0].severity, "error");
    assert.equal(drafts[0].startLine, 12);
    assert.equal(drafts[0].startColumn, 1);
    assert.equal(drafts[0].endColumn, 28);
    assert.match(drafts[0].message, /Suggested alternative/);
    assert.equal(drafts[1].severity, "warning");
    assert.equal(drafts[1].decision, "ask");
  });

  it("matches files by basename when the CLI path differs", () => {
    const drafts = draftsForPath(SAMPLE_SCAN, "orders.sql");
    assert.equal(drafts.length, 2);
  });

  it("parses CLI scan JSON and ignores leading log noise", () => {
    const parsed = parseCliJson(`note\n${JSON.stringify(SAMPLE_SCAN)}\n`, "orders.sql");
    assert.equal(parsed.files[0].diagnostics[0].rule_id, "WG001");
  });

  it("maps check --format json verdicts to a whole-file diagnostic", () => {
    const verdict = {
      decision: "block" as const,
      summary: "WG001 block: DROP TABLE is blocked.",
      rule_id: "WG001",
      reason: "DROP TABLE is blocked (prod.orders).",
      suggestion: "Clone first.",
      findings: [
        {
          rule_id: "WG001",
          rule_name: "drop_truncate",
          decision: "block" as const,
          reason: "DROP TABLE is blocked (prod.orders).",
          suggestion: "Clone first.",
        },
      ],
    };
    const result = verdictToScanResult(verdict, "drop.sql");
    const drafts = draftsForPath(result, "drop.sql");
    assert.equal(drafts.length, 1);
    assert.equal(drafts[0].startLine, 1);
    assert.equal(drafts[0].severity, "error");
    assert.equal(parseCliJson(JSON.stringify(verdict), "drop.sql").files[0].path, "drop.sql");
  });

  it("maps decisions to severities", () => {
    assert.equal(decisionToSeverity("block"), "error");
    assert.equal(decisionToSeverity("ask"), "warning");
    assert.equal(decisionToSeverity("allow"), "info");
  });

  it("counts errors and warnings", () => {
    const drafts = draftsForPath(SAMPLE_SCAN, "/repo/models/orders.sql");
    assert.deepEqual(countBySeverity(drafts), { errors: 1, warnings: 1 });
  });

  it("detects sql, python, and dbt file types", () => {
    assert.equal(languageFromPath("models/orders.sql"), "sql");
    assert.equal(languageFromPath("job.py"), "python");
    assert.equal(languageFromPath("x.txt", "jinja-sql"), "sql");
    assert.equal(languageFromPath("model.sql.jinja"), "sql");
    assert.equal(fileTypeEnabled(["sql"], "sql"), true);
    assert.equal(fileTypeEnabled(["sql"], "python"), false);
    assert.equal(fileTypeEnabled(["python"], "python", "python"), true);
  });

  it("includes the suggestion in the draft message", () => {
    const draft = diagnosticToDraft(SAMPLE_SCAN.files[0].diagnostics[0]);
    assert.match(draft.message, /WG001:/);
    assert.match(draft.message, /Clone or snapshot/);
  });

  it("rejects unknown JSON", () => {
    assert.throws(() => parseCliJson('{"hello":1}', "x.sql"), /did not contain/);
  });

  it("does not shift the end column right on multiline spans", () => {
    const draft = diagnosticToDraft({
      rule_id: "WG001",
      rule_name: "drop_truncate",
      decision: "block",
      severity: "error",
      message: "DROP TABLE is blocked.",
      range: {
        start: { line: 2, column: 5 },
        end: { line: 4, column: 1 },
      },
    });
    assert.equal(draft.startLine, 2);
    assert.equal(draft.startColumn, 5);
    assert.equal(draft.endLine, 4);
    assert.equal(draft.endColumn, 1);
  });

  it("still widens a zero-width single-line range", () => {
    const draft = diagnosticToDraft({
      rule_id: "WG001",
      rule_name: "drop_truncate",
      decision: "block",
      severity: "error",
      message: "DROP",
      range: {
        start: { line: 1, column: 1 },
        end: { line: 1, column: 1 },
      },
    });
    assert.equal(draft.endColumn, 2);
  });
});
