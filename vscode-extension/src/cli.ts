import { spawn } from "node:child_process";
import { delimiter } from "node:path";

import { parseCliJson } from "./diagnostics";
import type { GuardConfig, ScanResult } from "./types";

export type GuardErrorKind = "missing" | "failed" | "parse" | "timeout" | "aborted";

export class GuardCliError extends Error {
  readonly kind: GuardErrorKind;
  readonly detail?: string;
  readonly status?: number | null;

  constructor(message: string, kind: GuardErrorKind, detail?: string, status?: number | null) {
    super(message);
    this.name = "GuardCliError";
    this.kind = kind;
    this.detail = detail;
    this.status = status;
  }
}

export interface SpawnResult {
  stdout: string;
  stderr: string;
  status: number | null;
  error?: NodeJS.ErrnoException;
}

export interface SpawnOptions {
  cwd?: string;
  input?: string;
  timeout?: number;
  env?: NodeJS.ProcessEnv;
  signal?: AbortSignal;
}

export type SpawnFn = (command: string, args: string[], options: SpawnOptions) => Promise<SpawnResult>;

function abortedResult(stdout: string, stderr: string): SpawnResult {
  return {
    stdout,
    stderr,
    status: null,
    error: Object.assign(new Error("aborted"), { code: "ABORT" }),
  };
}

export const defaultSpawn: SpawnFn = (command, args, options) =>
  new Promise((resolve) => {
    if (options.signal?.aborted) {
      resolve(abortedResult("", ""));
      return;
    }
    const child = spawn(command, args, {
      cwd: options.cwd,
      env: options.env ?? process.env,
      stdio: ["pipe", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    let settled = false;
    const finish = (result: SpawnResult) => {
      if (settled) {
        return;
      }
      settled = true;
      if (timer) {
        clearTimeout(timer);
      }
      options.signal?.removeEventListener("abort", onAbort);
      resolve(result);
    };
    const onAbort = () => {
      child.kill();
      finish(abortedResult(stdout, stderr));
    };
    options.signal?.addEventListener("abort", onAbort);
    const timer =
      options.timeout && options.timeout > 0
        ? setTimeout(() => {
            child.kill();
            finish({
              stdout,
              stderr: stderr || "warehouse-guard timed out",
              status: null,
              error: Object.assign(new Error("timeout"), { code: "ETIMEDOUT" }),
            });
          }, options.timeout)
        : undefined;

    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => {
      stdout += chunk;
    });
    child.stderr.on("data", (chunk: string) => {
      stderr += chunk;
    });
    child.stdin.on("error", () => {
      // Child may exit before stdin is fully written (EPIPE). Ignore.
    });
    if (options.input != null) {
      child.stdin.end(options.input, "utf8");
    } else {
      child.stdin.end();
    }
    child.on("error", (error: NodeJS.ErrnoException) => {
      finish({ stdout, stderr, status: null, error });
    });
    child.on("close", (status) => {
      if (options.signal?.aborted) {
        finish(abortedResult(stdout, stderr));
        return;
      }
      finish({ stdout, stderr, status });
    });
  });

export function executableCandidates(config: Pick<GuardConfig, "executablePath">): string[] {
  const configured = config.executablePath.trim();
  if (configured) {
    return [configured];
  }
  return ["warehouse-guard", "python3", "python"];
}

export function argsForExecutable(executable: string, cliArgs: string[]): string[] {
  const base = executable.replace(/\\/g, "/").split("/").pop() ?? executable;
  if (base === "python" || base === "python3" || base === "python.exe" || base === "python3.exe") {
    return ["-m", "warehouse_guard", ...cliArgs];
  }
  return cliArgs;
}

export function scanCliCwd(scheme: string, workspaceRoot?: string): string | undefined {
  return scheme === "untitled" ? workspaceRoot : undefined;
}

export function buildScanArgs(options: {
  filename: string;
  language?: "sql" | "python";
  policyPath?: string;
  extraArgs?: string[];
  cwd?: string;
}): string[] {
  const args = ["scan", "--stdin", "--filename", options.filename, "--format", "json"];
  if (options.language) {
    args.push("--language", options.language);
  }
  if (options.policyPath) {
    args.push("--policy", options.policyPath);
  }
  if (options.cwd) {
    args.push("--cwd", options.cwd);
  }
  if (options.extraArgs?.length) {
    args.push(...options.extraArgs);
  }
  return args;
}

export function buildInitArgs(workspaceDir: string, install = true): string[] {
  const args = ["init", "--dir", workspaceDir];
  if (install) {
    args.push("--install");
  }
  return args;
}

export function looksLikeUnknownScan(stderr: string, stdout: string): boolean {
  const text = `${stderr}\n${stdout}`.toLowerCase();
  return (
    text.includes("invalid choice: 'scan'") ||
    text.includes('invalid choice: "scan"') ||
    text.includes("unrecognized arguments") ||
    /invalid choice: scan/.test(text)
  );
}

export function isMissingBinary(result: SpawnResult, executable: string): boolean {
  if (result.error?.code === "ENOENT") {
    return true;
  }
  const text = `${result.stderr}\n${result.error?.message ?? ""}`.toLowerCase();
  if (text.includes("not found") && text.includes("warehouse")) {
    return true;
  }
  if (result.error?.code === "ENOENT" || /spawn .* enoent/i.test(result.error?.message ?? "")) {
    return true;
  }
  const base = executable.replace(/\\/g, "/").split("/").pop() ?? executable;
  if ((base === "python" || base === "python3") && /no module named warehouse_guard/.test(text)) {
    return true;
  }
  return false;
}

async function runOne(
  spawnFn: SpawnFn,
  executable: string,
  cliArgs: string[],
  options: SpawnOptions,
): Promise<SpawnResult> {
  return spawnFn(executable, argsForExecutable(executable, cliArgs), options);
}

export async function runGuardCommand(
  config: Pick<GuardConfig, "executablePath" | "scanTimeoutMs">,
  cliArgs: string[],
  options: {
    cwd?: string;
    input?: string;
    spawnFn?: SpawnFn;
    env?: NodeJS.ProcessEnv;
    signal?: AbortSignal;
  } = {},
): Promise<{ executable: string; result: SpawnResult }> {
  const spawnFn = options.spawnFn ?? defaultSpawn;
  const timeout = config.scanTimeoutMs;
  const env = withPath(options.env ?? process.env);
  const candidates = executableCandidates(config);
  let last: { executable: string; result: SpawnResult } | undefined;

  for (const executable of candidates) {
    if (options.signal?.aborted) {
      throw new GuardCliError("warehouse-guard scan aborted", "aborted");
    }
    const result = await runOne(spawnFn, executable, cliArgs, {
      cwd: options.cwd,
      input: options.input,
      timeout,
      env,
      signal: options.signal,
    });
    last = { executable, result };
    if (result.error?.code === "ABORT" || options.signal?.aborted) {
      throw new GuardCliError("warehouse-guard scan aborted", "aborted", result.stderr, result.status);
    }
    if (result.error?.code === "ETIMEDOUT") {
      throw new GuardCliError(
        "warehouse-guard timed out",
        "timeout",
        result.stderr || result.stdout,
        result.status,
      );
    }
    if (isMissingBinary(result, executable)) {
      continue;
    }
    return last;
  }

  throw new GuardCliError(
    "warehouse-guard was not found",
    "missing",
    last?.result.stderr || last?.result.error?.message,
    last?.result.status,
  );
}

function withPath(env: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const extra = [`${process.env.HOME ?? ""}/.local/bin`, "/usr/local/bin"].filter(Boolean);
  const current = env.PATH ?? env.Path ?? "";
  const merged = [...extra, current].filter(Boolean).join(delimiter);
  return { ...env, PATH: merged };
}

export async function scanDocumentText(
  config: GuardConfig,
  options: {
    text: string;
    filename: string;
    language: "sql" | "python";
    cwd?: string;
    cliCwd?: string;
    spawnFn?: SpawnFn;
    signal?: AbortSignal;
  },
): Promise<ScanResult> {
  const scanArgs = buildScanArgs({
    filename: options.filename,
    language: options.language,
    policyPath: config.policyPath.trim() || undefined,
    extraArgs: config.extraArgs,
    cwd: options.cliCwd,
  });
  const first = await runGuardCommand(config, scanArgs, {
    cwd: options.cwd,
    input: options.text,
    spawnFn: options.spawnFn,
    signal: options.signal,
  });

  if (looksLikeUnknownScan(first.result.stderr, first.result.stdout) && options.language !== "sql") {
    throw new GuardCliError(
      "Inline Python diagnostics require warehouse-guard 0.1.1 or newer (the scan subcommand).",
      "failed",
      first.result.stderr,
      first.result.status,
    );
  }

  if (looksLikeUnknownScan(first.result.stderr, first.result.stdout) && options.language === "sql") {
    const checkArgs = [
      "check",
      "--sql",
      options.text,
      "--format",
      "json",
      ...(config.policyPath.trim() ? ["--policy", config.policyPath.trim()] : []),
      ...(options.cliCwd ? ["--cwd", options.cliCwd] : []),
      ...config.extraArgs,
    ];
    const fallback = await runGuardCommand(config, checkArgs, {
      cwd: options.cwd,
      spawnFn: options.spawnFn,
      signal: options.signal,
    });
    return parseSpawnedJson(fallback.result, options.filename);
  }

  return parseSpawnedJson(first.result, options.filename);
}

export function parseSpawnedJson(result: SpawnResult, fallbackPath: string): ScanResult {
  if (result.error?.code === "ABORT") {
    throw new GuardCliError("warehouse-guard scan aborted", "aborted", result.stderr, result.status);
  }
  if (result.error?.code === "ETIMEDOUT") {
    throw new GuardCliError("warehouse-guard timed out", "timeout", result.stderr, result.status);
  }
  const combined = `${result.stderr}\n${result.stdout}`;
  if (result.status === 2 && !result.stdout.trim()) {
    throw new GuardCliError(
      result.stderr.trim() || "warehouse-guard failed",
      "failed",
      result.stderr,
      result.status,
    );
  }
  try {
    return parseCliJson(result.stdout, fallbackPath);
  } catch (error) {
    if (result.status === 2 || /warehouse-guard:/.test(combined)) {
      throw new GuardCliError(
        result.stderr.trim() || (error instanceof Error ? error.message : "warehouse-guard failed"),
        "failed",
        result.stderr || result.stdout,
        result.status,
      );
    }
    throw new GuardCliError(
      error instanceof Error ? error.message : "warehouse-guard output was not JSON",
      "parse",
      result.stdout || result.stderr,
      result.status,
    );
  }
}

export async function runInit(
  config: GuardConfig,
  workspaceDir: string,
  spawnFn?: SpawnFn,
): Promise<{ stdout: string; stderr: string }> {
  const args = buildInitArgs(workspaceDir, true);
  const { result } = await runGuardCommand(config, args, { cwd: workspaceDir, spawnFn });
  if (result.status && result.status !== 0) {
    throw new GuardCliError(
      result.stderr.trim() || "warehouse-guard init failed",
      "failed",
      result.stderr || result.stdout,
      result.status,
    );
  }
  return { stdout: result.stdout, stderr: result.stderr };
}
