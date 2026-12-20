import assert from "node:assert/strict";

import { ScanSession, clampDraftToDocument, shouldApplyScan } from "../scanSession";

describe("ScanSession generations", () => {
  it("increments per URI and treats older generations as stale", () => {
    const session = new ScanSession();
    const first = session.start("file:///a.sql");
    const second = session.start("file:///a.sql");
    assert.equal(first.generation, 1);
    assert.equal(second.generation, 2);
    assert.equal(first.signal.aborted, true);
    assert.equal(second.signal.aborted, false);
    assert.equal(session.isCurrent("file:///a.sql", first.generation), false);
    assert.equal(session.isCurrent("file:///a.sql", second.generation), true);
  });

  it("close invalidates in-flight scans so diagnostics cannot reappear", () => {
    const session = new ScanSession();
    const started = session.start("file:///a.sql");
    session.close("file:///a.sql");
    assert.equal(started.signal.aborted, true);
    assert.equal(session.isCurrent("file:///a.sql", started.generation), false);
    assert.equal(
      shouldApplyScan({
        generation: started.generation,
        currentGeneration: session.current("file:///a.sql"),
        capturedVersion: 1,
        currentVersion: 1,
        documentOpen: false,
      }),
      false,
    );
  });

  it("rejects out-of-order results when the document version changed", () => {
    assert.equal(
      shouldApplyScan({
        generation: 2,
        currentGeneration: 2,
        capturedVersion: 3,
        currentVersion: 4,
        documentOpen: true,
      }),
      false,
    );
    assert.equal(
      shouldApplyScan({
        generation: 2,
        currentGeneration: 2,
        capturedVersion: 4,
        currentVersion: 4,
        documentOpen: true,
      }),
      true,
    );
  });

  it("cancelAll aborts every in-flight scan", () => {
    const session = new ScanSession();
    const a = session.start("file:///a.sql");
    const b = session.start("file:///b.sql");
    session.cancelAll();
    assert.equal(a.signal.aborted, true);
    assert.equal(b.signal.aborted, true);
    assert.equal(session.isCurrent("file:///a.sql", a.generation), false);
  });
});

describe("clampDraftToDocument", () => {
  const lengths = (line: number) => [10, 4, 8][line] ?? 0;

  it("clamps ranges that extend past the last line or column", () => {
    assert.deepEqual(
      clampDraftToDocument({ startLine: 1, startColumn: 1, endLine: 9, endColumn: 99 }, 3, lengths),
      { startLine: 1, startColumn: 1, endLine: 3, endColumn: 9 },
    );
    assert.deepEqual(
      clampDraftToDocument({ startLine: 9, startColumn: 1, endLine: 12, endColumn: 99 }, 3, lengths),
      { startLine: 3, startColumn: 1, endLine: 3, endColumn: 9 },
    );
  });

  it("keeps a valid in-bounds range", () => {
    assert.deepEqual(
      clampDraftToDocument({ startLine: 2, startColumn: 2, endLine: 2, endColumn: 4 }, 3, lengths),
      { startLine: 2, startColumn: 2, endLine: 2, endColumn: 4 },
    );
  });
});
