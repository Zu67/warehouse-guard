import assert from "node:assert/strict";

import { readGuardConfig } from "../config";
import { DEFAULT_CONFIG } from "../types";

describe("readGuardConfig", () => {
  it("returns defaults when settings are empty", () => {
    assert.deepEqual(
      readGuardConfig(() => undefined),
      DEFAULT_CONFIG,
    );
  });

  it("reads mixed settings and ignores wrong types", () => {
    const values: Record<string, unknown> = {
      executablePath: "/bin/warehouse-guard",
      runOnSave: false,
      extraArgs: ["--policy", "x.yaml"],
      scanTimeoutMs: 500,
      enabledFileTypes: ["sql", 1, "python"],
    };
    const config = readGuardConfig((key) => values[key]);
    assert.equal(config.executablePath, "/bin/warehouse-guard");
    assert.equal(config.runOnSave, false);
    assert.deepEqual(config.extraArgs, ["--policy", "x.yaml"]);
    assert.equal(config.scanTimeoutMs, 1000);
    assert.deepEqual(config.enabledFileTypes, ["sql", "python"]);
  });
});
