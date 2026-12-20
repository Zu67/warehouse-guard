export interface ApplyScanInput {
  generation: number;
  currentGeneration: number;
  capturedVersion: number;
  currentVersion: number;
  documentOpen: boolean;
}

export function shouldApplyScan(input: ApplyScanInput): boolean {
  return (
    input.documentOpen &&
    input.generation === input.currentGeneration &&
    input.capturedVersion === input.currentVersion
  );
}

export class ScanSession {
  private readonly generations = new Map<string, number>();
  private readonly controllers = new Map<string, AbortController>();

  current(uri: string): number {
    return this.generations.get(uri) ?? 0;
  }

  start(uri: string): { generation: number; signal: AbortSignal } {
    this.controllers.get(uri)?.abort();
    const controller = new AbortController();
    this.controllers.set(uri, controller);
    const generation = this.current(uri) + 1;
    this.generations.set(uri, generation);
    return { generation, signal: controller.signal };
  }

  isCurrent(uri: string, generation: number): boolean {
    return this.current(uri) === generation;
  }

  close(uri: string): void {
    this.controllers.get(uri)?.abort();
    this.controllers.delete(uri);
    this.generations.set(uri, this.current(uri) + 1);
  }

  cancelAll(): void {
    for (const [uri, controller] of this.controllers) {
      controller.abort();
      this.generations.set(uri, this.current(uri) + 1);
    }
    this.controllers.clear();
  }
}

export interface DraftRange {
  startLine: number;
  startColumn: number;
  endLine: number;
  endColumn: number;
}

export function clampDraftToDocument(
  range: DraftRange,
  lineCount: number,
  lineLengthAt: (zeroIndexedLine: number) => number,
): DraftRange {
  if (lineCount <= 0) {
    return { startLine: 1, startColumn: 1, endLine: 1, endColumn: 1 };
  }
  const maxLine = lineCount;
  const startLine = Math.min(maxLine, Math.max(1, range.startLine));
  const endLine = Math.min(maxLine, Math.max(startLine, range.endLine));
  const startMax = Math.max(1, lineLengthAt(startLine - 1) + 1);
  const endMax = Math.max(1, lineLengthAt(endLine - 1) + 1);
  const startColumn = Math.min(startMax, Math.max(1, range.startColumn));
  const endColumn = Math.min(endMax, Math.max(startLine === endLine ? startColumn : 1, range.endColumn));
  return { startLine, startColumn, endLine, endColumn };
}
