import { DEFAULT_CONFIG, type GuardConfig } from "./types";

export type ConfigGetter = (key: string) => unknown;

function asString(value: unknown, fallback: string): string {
  return typeof value === "string" ? value : fallback;
}

function asBoolean(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function asNumber(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function asStringArray(value: unknown, fallback: string[]): string[] {
  if (!Array.isArray(value)) {
    return fallback;
  }
  return value.filter((item): item is string => typeof item === "string");
}

export function readGuardConfig(get: ConfigGetter): GuardConfig {
  return {
    executablePath: asString(get("executablePath"), DEFAULT_CONFIG.executablePath),
    runOnSave: asBoolean(get("runOnSave"), DEFAULT_CONFIG.runOnSave),
    runOnOpen: asBoolean(get("runOnOpen"), DEFAULT_CONFIG.runOnOpen),
    enabledFileTypes: asStringArray(get("enabledFileTypes"), DEFAULT_CONFIG.enabledFileTypes),
    extraArgs: asStringArray(get("extraArgs"), DEFAULT_CONFIG.extraArgs),
    policyPath: asString(get("policyPath"), DEFAULT_CONFIG.policyPath),
    enableStatusBar: asBoolean(get("enableStatusBar"), DEFAULT_CONFIG.enableStatusBar),
    scanTimeoutMs: Math.max(1000, asNumber(get("scanTimeoutMs"), DEFAULT_CONFIG.scanTimeoutMs)),
    excludeGlobs: asStringArray(get("excludeGlobs"), DEFAULT_CONFIG.excludeGlobs),
  };
}
