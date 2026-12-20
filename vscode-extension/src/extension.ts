import * as vscode from "vscode";

import { GuardCliError, runInit, scanDocumentText } from "./cli";
import { readGuardConfig } from "./config";
import { countBySeverity, draftsForPath, fileTypeEnabled, languageFromPath } from "./diagnostics";
import { ScanSession, clampDraftToDocument, shouldApplyScan } from "./scanSession";
import type { DiagnosticDraft, GuardConfig } from "./types";
import { INSTALL_INSTRUCTIONS } from "./types";

const COLLECTION_NAME = "warehouse-guard";
const OUTPUT_NAME = "warehouse-guard";
const DOCS_URL = "https://github.com/Zu67/warehouse-guard#readme";
const PYPI_URL = "https://pypi.org/project/warehouse-guard/";

let output: vscode.OutputChannel | undefined;
let collection: vscode.DiagnosticCollection | undefined;
let statusItem: vscode.StatusBarItem | undefined;
let missingPrompted = false;
const scanSession = new ScanSession();

export function activate(context: vscode.ExtensionContext): void {
  output = vscode.window.createOutputChannel(OUTPUT_NAME);
  collection = vscode.languages.createDiagnosticCollection(COLLECTION_NAME);
  statusItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 80);
  statusItem.command = "warehouse-guard.scanActiveFile";
  statusItem.tooltip = "warehouse-guard";
  statusItem.text = "$(shield) WG";

  context.subscriptions.push(output, collection, statusItem);

  const scanActive = () => {
    const editor = vscode.window.activeTextEditor;
    if (editor) {
      void scanUri(editor.document, { revealOutput: false, interactive: true });
    } else {
      vscode.window.showInformationMessage("Open a SQL or Python file to scan with warehouse-guard.");
    }
  };

  context.subscriptions.push(
    vscode.commands.registerCommand("warehouse-guard.scanActiveFile", scanActive),
    vscode.commands.registerCommand("warehouse-guard.scanWorkspace", () => scanWorkspace()),
    vscode.commands.registerCommand("warehouse-guard.installHooks", () => installHooks()),
    vscode.commands.registerCommand("warehouse-guard.showOutput", () => output?.show(true)),
    vscode.commands.registerCommand("warehouse-guard.configureExecutable", () =>
      vscode.commands.executeCommand("workbench.action.openSettings", "warehouseGuard.executablePath"),
    ),
    vscode.commands.registerCommand("warehouse-guard.showInstallInstructions", () => showInstallInstructions()),
    vscode.workspace.onDidSaveTextDocument((document) => {
      if (readConfig().runOnSave) {
        void scanUri(document, { revealOutput: false, interactive: false });
      }
    }),
    vscode.workspace.onDidOpenTextDocument((document) => {
      if (readConfig().runOnOpen) {
        void scanUri(document, { revealOutput: false, interactive: false });
      }
    }),
    vscode.workspace.onDidCloseTextDocument((document) => {
      scanSession.close(document.uri.toString());
      collection?.delete(document.uri);
      refreshStatus();
    }),
    vscode.window.onDidChangeActiveTextEditor((editor) => {
      if (editor && readConfig().runOnOpen) {
        void scanUri(editor.document, { revealOutput: false, interactive: false });
      } else {
        refreshStatus();
      }
    }),
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (event.affectsConfiguration("warehouseGuard")) {
        const config = readConfig();
        if (config.enableStatusBar) {
          statusItem?.show();
        } else {
          statusItem?.hide();
        }
        const editor = vscode.window.activeTextEditor;
        if (editor) {
          void scanUri(editor.document, { revealOutput: false, interactive: false });
        }
      }
    }),
  );

  const config = readConfig();
  if (config.enableStatusBar) {
    statusItem.show();
  }
  const editor = vscode.window.activeTextEditor;
  if (editor && config.runOnOpen) {
    void scanUri(editor.document, { revealOutput: false, interactive: false });
  } else {
    refreshStatus();
  }
}

export function deactivate(): void {
  scanSession.cancelAll();
  collection?.dispose();
  output?.dispose();
  statusItem?.dispose();
}

function readConfig(): GuardConfig {
  const inspect = vscode.workspace.getConfiguration("warehouseGuard");
  return readGuardConfig((key) => inspect.get(key));
}

function workspaceFolderFor(uri?: vscode.Uri): vscode.WorkspaceFolder | undefined {
  if (uri) {
    return vscode.workspace.getWorkspaceFolder(uri) ?? vscode.workspace.workspaceFolders?.[0];
  }
  return vscode.workspace.workspaceFolders?.[0];
}

function log(message: string): void {
  const stamp = new Date().toISOString();
  output?.appendLine(`[${stamp}] ${message}`);
}

function documentIsOpen(uri: vscode.Uri): boolean {
  return vscode.workspace.textDocuments.some((item) => item.uri.toString() === uri.toString());
}

function toVsCodeDiagnostic(draft: DiagnosticDraft, document: vscode.TextDocument): vscode.Diagnostic {
  const clamped = clampDraftToDocument(
    {
      startLine: draft.startLine,
      startColumn: draft.startColumn,
      endLine: draft.endLine,
      endColumn: draft.endColumn,
    },
    document.lineCount,
    (line) => document.lineAt(line).text.length,
  );
  const range = new vscode.Range(
    Math.max(0, clamped.startLine - 1),
    Math.max(0, clamped.startColumn - 1),
    Math.max(0, clamped.endLine - 1),
    Math.max(0, clamped.endColumn - 1),
  );
  const severity =
    draft.severity === "error"
      ? vscode.DiagnosticSeverity.Error
      : draft.severity === "warning"
        ? vscode.DiagnosticSeverity.Warning
        : vscode.DiagnosticSeverity.Information;
  const diagnostic = new vscode.Diagnostic(range, draft.message, severity);
  diagnostic.source = draft.source;
  diagnostic.code = {
    value: draft.ruleId,
    target: vscode.Uri.parse(DOCS_URL),
  };
  return diagnostic;
}

async function scanUri(
  document: vscode.TextDocument,
  options: { revealOutput: boolean; interactive: boolean },
): Promise<void> {
  if (document.uri.scheme !== "file" && document.uri.scheme !== "untitled") {
    return;
  }
  const config = readConfig();
  const language = languageFromPath(document.fileName, document.languageId);
  if (!fileTypeEnabled(config.enabledFileTypes, language, document.languageId) || !language) {
    refreshStatus();
    return;
  }

  const folder = workspaceFolderFor(document.uri);
  const processCwd = folder?.uri.fsPath;
  const filename =
    document.uri.scheme === "untitled"
      ? `untitled.${language === "python" ? "py" : "sql"}`
      : document.uri.fsPath;
  const cliCwd = document.uri.scheme === "untitled" ? processCwd : undefined;
  const uriKey = document.uri.toString();
  const { generation, signal } = scanSession.start(uriKey);
  const capturedVersion = document.version;

  log(`Scanning ${filename} (${language})`);
  try {
    const result = await scanDocumentText(config, {
      text: document.getText(),
      filename,
      language,
      cwd: processCwd,
      cliCwd,
      signal,
    });
    if (
      !shouldApplyScan({
        generation,
        currentGeneration: scanSession.current(uriKey),
        capturedVersion,
        currentVersion: document.version,
        documentOpen: documentIsOpen(document.uri),
      })
    ) {
      return;
    }
    const drafts = draftsForPath(result, filename);
    const diagnostics = drafts.map((draft) => toVsCodeDiagnostic(draft, document));
    collection?.set(document.uri, diagnostics);
    const { errors, warnings } = countBySeverity(drafts);
    log(
      `Finished ${filename}: ${drafts.length} finding(s) (${errors} error(s), ${warnings} warning(s)) tool=${result.tool_version ?? "unknown"}`,
    );
    if (options.revealOutput) {
      output?.show(true);
    }
    refreshStatus();
  } catch (error) {
    if (error instanceof GuardCliError && error.kind === "aborted") {
      return;
    }
    if (
      !shouldApplyScan({
        generation,
        currentGeneration: scanSession.current(uriKey),
        capturedVersion,
        currentVersion: document.version,
        documentOpen: documentIsOpen(document.uri),
      })
    ) {
      return;
    }
    collection?.delete(document.uri);
    await handleCliError(error, options.interactive);
    refreshStatus();
  }
}

async function scanWorkspace(): Promise<void> {
  const folder = workspaceFolderFor();
  if (!folder) {
    vscode.window.showErrorMessage("Open a workspace folder to scan with warehouse-guard.");
    return;
  }
  const config = readConfig();
  const include = new vscode.RelativePattern(folder, "**/*.{sql,ddl,dml,py,pyw}");
  const exclude = `{${config.excludeGlobs.join(",")}}`;
  const uris = await vscode.workspace.findFiles(include, exclude, 400);
  let scanned = 0;
  await vscode.window.withProgress(
    {
      location: vscode.ProgressLocation.Notification,
      title: "warehouse-guard: scanning workspace",
      cancellable: true,
    },
    async (progress, token) => {
      for (const uri of uris) {
        if (token.isCancellationRequested) {
          break;
        }
        const document = await vscode.workspace.openTextDocument(uri);
        const language = languageFromPath(document.fileName, document.languageId);
        if (!fileTypeEnabled(config.enabledFileTypes, language, document.languageId)) {
          continue;
        }
        await scanUri(document, { revealOutput: false, interactive: false });
        scanned += 1;
        progress.report({ message: document.fileName, increment: 100 / Math.max(uris.length, 1) });
      }
    },
  );
  vscode.window.showInformationMessage(`warehouse-guard scanned ${scanned} file(s).`);
  output?.show(true);
}

async function installHooks(): Promise<void> {
  const folder = workspaceFolderFor(vscode.window.activeTextEditor?.document.uri);
  if (!folder) {
    vscode.window.showErrorMessage("Open a workspace folder to install warehouse-guard hooks.");
    return;
  }
  const config = readConfig();
  log(`Installing hooks in ${folder.uri.fsPath}`);
  try {
    const { stdout, stderr } = await runInit(config, folder.uri.fsPath);
    if (stdout) {
      output?.appendLine(stdout.trimEnd());
    }
    if (stderr) {
      output?.appendLine(stderr.trimEnd());
    }
    vscode.window
      .showInformationMessage(
        "Installed warehouse-guard hooks for Cursor (.cursor/hooks.json) and Claude Code (.claude/settings.json).",
        "Show Output",
      )
      .then((choice) => {
        if (choice === "Show Output") {
          output?.show(true);
        }
      });
  } catch (error) {
    await handleCliError(error, true);
  }
}

async function showInstallInstructions(): Promise<void> {
  output?.clear();
  output?.appendLine(INSTALL_INSTRUCTIONS);
  output?.show(true);
  const choice = await vscode.window.showInformationMessage(
    "Install warehouse-guard with pip, then set warehouseGuard.executablePath if it is not on PATH.",
    "Open PyPI",
    "Configure Path",
  );
  if (choice === "Open PyPI") {
    await vscode.env.openExternal(vscode.Uri.parse(PYPI_URL));
  } else if (choice === "Configure Path") {
    await vscode.commands.executeCommand("workbench.action.openSettings", "warehouseGuard.executablePath");
  }
}

async function handleCliError(error: unknown, interactive: boolean): Promise<void> {
  if (error instanceof GuardCliError && error.kind === "missing") {
    log(`Missing CLI: ${error.detail ?? error.message}`);
    setStatus("missing");
    if (!interactive && missingPrompted) {
      return;
    }
    missingPrompted = true;
    const choice = await vscode.window.showWarningMessage(
      "warehouse-guard CLI was not found. Install it with pip or set warehouseGuard.executablePath.",
      "Configure Path",
      "Install Instructions",
    );
    if (choice === "Configure Path") {
      await vscode.commands.executeCommand("workbench.action.openSettings", "warehouseGuard.executablePath");
    } else if (choice === "Install Instructions") {
      await showInstallInstructions();
    }
    return;
  }
  const message = error instanceof Error ? error.message : String(error);
  const detail = error instanceof GuardCliError ? error.detail : undefined;
  log(`Error: ${message}${detail ? `\n${detail}` : ""}`);
  setStatus("error");
  if (interactive) {
    vscode.window.showErrorMessage(`warehouse-guard: ${message}`, "Show Output").then((choice) => {
      if (choice === "Show Output") {
        output?.show(true);
      }
    });
  }
}

function setStatus(kind: "ok" | "missing" | "error" | "findings", errors = 0, warnings = 0): void {
  if (!statusItem) {
    return;
  }
  if (!readConfig().enableStatusBar) {
    statusItem.hide();
    return;
  }
  statusItem.show();
  if (kind === "missing") {
    statusItem.text = "$(circle-slash) WG";
    statusItem.tooltip = "warehouse-guard CLI was not found";
    statusItem.backgroundColor = new vscode.ThemeColor("statusBarItem.warningBackground");
    return;
  }
  if (kind === "error") {
    statusItem.text = "$(error) WG";
    statusItem.tooltip = "warehouse-guard scan failed — open the output channel";
    statusItem.backgroundColor = new vscode.ThemeColor("statusBarItem.errorBackground");
    return;
  }
  statusItem.backgroundColor = undefined;
  if (kind === "findings") {
    if (errors > 0) {
      statusItem.text = `$(error) WG ${errors}`;
      statusItem.tooltip = `${errors} error(s), ${warnings} warning(s)`;
      statusItem.backgroundColor = new vscode.ThemeColor("statusBarItem.errorBackground");
      return;
    }
    if (warnings > 0) {
      statusItem.text = `$(warning) WG ${warnings}`;
      statusItem.tooltip = `${warnings} warning(s)`;
      statusItem.backgroundColor = new vscode.ThemeColor("statusBarItem.warningBackground");
      return;
    }
  }
  statusItem.text = "$(shield) WG";
  statusItem.tooltip = "No warehouse-guard findings";
}

function refreshStatus(): void {
  const editor = vscode.window.activeTextEditor;
  if (!editor || !collection) {
    setStatus("ok");
    return;
  }
  const diagnostics = collection.get(editor.document.uri) ?? [];
  const errors = diagnostics.filter((item) => item.severity === vscode.DiagnosticSeverity.Error).length;
  const warnings = diagnostics.filter((item) => item.severity === vscode.DiagnosticSeverity.Warning).length;
  setStatus("findings", errors, warnings);
}
