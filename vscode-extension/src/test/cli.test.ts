import assert from "node:assert/strict";

import {
  GuardCliError,
  argsForExecutable,
  buildInitArgs,
  buildScanArgs,
  executableCandidates,
  isMissingBinary,
  looksLikeUnknownScan,
  parseSpawnedJson,
  runGuardCommand,
  runInit,
  scanDocumentText,
  type SpawnFn,
  type SpawnResult,
} from "../cli";
import { DEFAULT_CONFIG } from "../types";

function ok(stdout: string, status = 0): SpawnResult {
  return { stdout, stderr: "", status };
}

describe("CLI argument builders", () => {
  it("builds scan argv for stdin JSON diagnostics", () => {
    assert.deepEqual(
      buildScanArgs({
        filename: "models/orders.sql",
        language: "sql",
        policyPath: "/repo/warehouse-guard.yaml",
        extraArgs: ["--policy", "custom.yaml"],
        cwd: "/repo",
      }),
      [
        "scan",
        "--stdin",
        "--filename",
        "models/orders.sql",
        "--format",
        "json",
        "--language",
        "sql",
        "--policy",
        "/repo/warehouse-guard.yaml",
        "--cwd",
        "/repo",
        "--policy",
        "custom.yaml",
      ],
    );
  });

  it("builds init --install for the workspace", () => {
    assert.deepEqual(buildInitArgs("/repo/project", true), [
      "init",
      "--dir",
      "/repo/project",
      "--install",
    ]);
    assert.deepEqual(buildInitArgs("/repo/project", false), ["init", "--dir", "/repo/project"]);
  });

  it("uses python -m warehouse_guard when the executable is python", () => {
    assert.deepEqual(argsForExecutable("python3", ["scan", "--help"]), [
      "-m",
      "warehouse_guard",
      "scan",
      "--help",
    ]);
    assert.deepEqual(argsForExecutable("/usr/bin/warehouse-guard", ["scan"]), ["scan"]);
  });

  it("prefers a configured executable path", () => {
    assert.deepEqual(executableCandidates({ executablePath: "/opt/wg" }), ["/opt/wg"]);
    assert.equal(executableCandidates({ executablePath: " " })[0], "warehouse-guard");
  });
});

describe("CLI error handling", () => {
  it("detects a missing binary", () => {
    const result: SpawnResult = {
      stdout: "",
      stderr: "",
      status: null,
      error: Object.assign(new Error("spawn warehouse-guard ENOENT"), { code: "ENOENT" }),
    };
    assert.equal(isMissingBinary(result, "warehouse-guard"), true);
  });

  it("detects an old CLI without scan", () => {
    assert.equal(looksLikeUnknownScan("argument scan: invalid choice: 'scan'", ""), true);
    assert.equal(looksLikeUnknownScan("", "ok"), false);
  });

  it("throws missing when every candidate is ENOENT", async () => {
    const spawnFn: SpawnFn = async () => ({
      stdout: "",
      stderr: "",
      status: null,
      error: Object.assign(new Error("ENOENT"), { code: "ENOENT" }),
    });
    await assert.rejects(
      () => runGuardCommand(DEFAULT_CONFIG, ["scan"], { spawnFn }),
      (error: unknown) => error instanceof GuardCliError && error.kind === "missing",
    );
  });

  it("surfaces policy failures as failed, not parse errors", () => {
    assert.throws(
      () =>
        parseSpawnedJson(
          { stdout: "", stderr: "warehouse-guard: Policy file not found: x.yaml\n", status: 2 },
          "x.sql",
        ),
      (error: unknown) => error instanceof GuardCliError && error.kind === "failed",
    );
  });

  it("parses successful scan JSON including non-zero exit 20", () => {
    const payload = {
      version: 1,
      tool: "warehouse-guard",
      files: [
        {
          path: "drop.sql",
          language: "sql",
          diagnostics: [
            {
              rule_id: "WG001",
              rule_name: "drop_truncate",
              decision: "block",
              severity: "error",
              message: "DROP TABLE is blocked.",
              range: { start: { line: 1, column: 1 }, end: { line: 1, column: 12 } },
            },
          ],
        },
      ],
    };
    const result = parseSpawnedJson(ok(JSON.stringify(payload), 20), "drop.sql");
    assert.equal(result.files[0].diagnostics[0].rule_id, "WG001");
  });
});

describe("scanDocumentText", () => {
  it("sends file text on stdin to scan", async () => {
    const calls: Array<{ command: string; args: string[]; input?: string }> = [];
    const spawnFn: SpawnFn = async (command, args, options) => {
      calls.push({ command, args, input: options.input });
      return ok(
        JSON.stringify({
          version: 1,
          tool: "warehouse-guard",
          files: [{ path: "job.py", language: "python", diagnostics: [] }],
        }),
      );
    };
    const result = await scanDocumentText(DEFAULT_CONFIG, {
      text: 'q = "SELECT 1"',
      filename: "job.py",
      language: "python",
      cwd: "/repo",
      spawnFn,
    });
    assert.equal(result.files[0].language, "python");
    assert.equal(calls[0].args[0], "scan");
    assert.equal(calls[0].input, 'q = "SELECT 1"');
    assert.ok(calls[0].args.includes("python"));
  });

  it("falls back to check --sql when scan is unknown", async () => {
    let calls = 0;
    const spawnFn: SpawnFn = async (_command, args) => {
      calls += 1;
      if (args[0] === "scan" || args.includes("scan")) {
        return {
          stdout: "",
          stderr: "argument command: invalid choice: 'scan' (choose from 'check', 'init', 'eval')\n",
          status: 2,
        };
      }
      return ok(
        JSON.stringify({
          decision: "block",
          findings: [{ rule_id: "WG001", decision: "block", reason: "DROP", suggestion: "don't" }],
        }),
        20,
      );
    };
    const result = await scanDocumentText(DEFAULT_CONFIG, {
      text: "DROP TABLE prod.t",
      filename: "drop.sql",
      language: "sql",
      spawnFn,
    });
    assert.equal(calls, 2);
    assert.equal(result.files[0].diagnostics[0].rule_id, "WG001");
  });

  it("does not fall back to check for python files", async () => {
    const spawnFn: SpawnFn = async () => ({
      stdout: "",
      stderr: "invalid choice: 'scan'",
      status: 2,
    });
    await assert.rejects(
      () =>
        scanDocumentText(DEFAULT_CONFIG, {
          text: "print(1)",
          filename: "job.py",
          language: "python",
          spawnFn,
        }),
      (error: unknown) =>
        error instanceof GuardCliError &&
        error.kind === "failed" &&
        /0\.1\.1/.test(error.message),
    );
  });
});

describe("runInit", () => {
  it("runs init --install in the workspace directory", async () => {
    const spawnFn: SpawnFn = async (_command, args, options) => {
      assert.deepEqual(args, ["init", "--dir", "/repo", "--install"]);
      assert.equal(options.cwd, "/repo");
      return ok("Installed Cursor hooks\n");
    };
    const result = await runInit(DEFAULT_CONFIG, "/repo", spawnFn);
    assert.match(result.stdout, /Installed Cursor hooks/);
  });

  it("raises when init exits non-zero", async () => {
    const spawnFn: SpawnFn = async () => ({
      stdout: "",
      stderr: "warehouse-guard: boom\n",
      status: 2,
    });
    await assert.rejects(
      () => runInit(DEFAULT_CONFIG, "/repo", spawnFn),
      (error: unknown) => error instanceof GuardCliError && error.kind === "failed",
    );
  });
});
