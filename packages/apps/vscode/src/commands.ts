import * as vscode from "vscode";
import {
  BoundedResultHistory,
  DOCUMENT_COMMANDS,
  executeTypedCommand,
  resultDocument,
  type RefreshCommandResult,
  type ResultDocument,
  type RoutesCommandResult,
  type SourceLocation,
  type StackemicDocumentCommandId,
  type SuccessfulCommandResult,
  StackemicCommandError,
} from "./commandResults";
import {
  resolveCommandDocument,
  type CommandDocument,
  type CommandTargetHost,
  type CommandWorkspaceFolder,
} from "./commandTargets";
import { getClient, getOutputChannel } from "./server";

const RESULT_SCHEME = "stackemic-result";
const RESULT_HISTORY_LIMIT = 12;
const PYTHON_EXCLUDE = "**/{.git,.venv,venv,node_modules}/**";

export interface CommandLifecycleEvent {
  command: StackemicDocumentCommandId;
  phase: "running" | "succeeded" | "failed";
  uri?: string;
  error?: StackemicCommandError;
}

export interface CommandIntegrationHooks {
  onRoutes?(result: RoutesCommandResult, sourceUri: string): Promise<void> | void;
  onMetadataRefreshed?(result: RefreshCommandResult, sourceUri: string): Promise<void> | void;
  onCommandState?(event: CommandLifecycleEvent): Promise<void> | void;
  onCommandError?(error: StackemicCommandError, command: StackemicDocumentCommandId): Promise<void> | void;
}

interface CommandInvocation {
  source?: SourceLocation;
  uri?: string;
}

class ResultDocumentProvider implements vscode.TextDocumentContentProvider, vscode.Disposable {
  private readonly emitter = new vscode.EventEmitter<vscode.Uri>();
  private readonly documents = new BoundedResultHistory<string>(RESULT_HISTORY_LIMIT);
  private sequence = 0;

  readonly onDidChange = this.emitter.event;

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.documents.get(uri.toString()) ?? "";
  }

  createDocument(document: ResultDocument): vscode.Uri {
    this.sequence += 1;
    const title = document.title.replace(/[\\/:*?"<>|]/g, " ").replace(/\s+/g, " ").trim() || "Stackemic Result";
    const extension = document.language === "json" ? "json" : "md";
    const uri = vscode.Uri.from({
      scheme: RESULT_SCHEME,
      path: `/${title} ${this.sequence}.${extension}`,
    });
    this.documents.set(uri.toString(), document.contents);
    this.emitter.fire(uri);
    return uri;
  }

  closeDocument(uri: vscode.Uri): void {
    this.documents.delete(uri.toString());
  }

  dispose(): void {
    this.documents.clear();
    this.emitter.dispose();
  }
}

function workspaceFolder(folder: vscode.WorkspaceFolder): CommandWorkspaceFolder {
  return { uri: folder.uri.toString(), name: folder.name, path: folder.uri.fsPath };
}

async function pythonDocument(uri: vscode.Uri): Promise<CommandDocument | undefined> {
  if (uri.scheme !== "file") {
    return undefined;
  }
  try {
    const document = await vscode.workspace.openTextDocument(uri);
    if (document.languageId !== "python") {
      return undefined;
    }
    return { uri: document.uri.toString(), path: document.fileName, text: document.getText() };
  } catch {
    return undefined;
  }
}

function targetHost(): CommandTargetHost {
  return {
    activePythonDocument: () => {
      const document = vscode.window.activeTextEditor?.document;
      if (!document || document.languageId !== "python") {
        return undefined;
      }
      return { uri: document.uri.toString(), path: document.fileName, text: document.getText() };
    },
    openPythonDocument: (uri) => pythonDocument(vscode.Uri.parse(uri)),
    folderForUri: (uri) => {
      const folder = vscode.workspace.getWorkspaceFolder(vscode.Uri.parse(uri));
      return folder ? workspaceFolder(folder) : undefined;
    },
    workspaceFolders: () => (vscode.workspace.workspaceFolders ?? []).map(workspaceFolder),
    selectWorkspaceFolder: async (folders) => {
      const selected = await vscode.window.showQuickPick(
        folders.map((folder) => ({ label: folder.name, description: folder.path, folder })),
        { title: "Select Stackemic workspace", placeHolder: "Choose workspace folder" },
      );
      return selected?.folder;
    },
    openPythonDocuments: (folder) => vscode.workspace.textDocuments
      .filter((document) => document.languageId === "python"
        && vscode.workspace.getWorkspaceFolder(document.uri)?.uri.toString() === folder.uri)
      .map((document) => ({ uri: document.uri.toString(), path: document.fileName, text: document.getText() })),
    findPythonDocumentUris: async (folder) => {
      const root = vscode.Uri.parse(folder.uri);
      const files = await vscode.workspace.findFiles(
        new vscode.RelativePattern(root, "**/*.py"),
        PYTHON_EXCLUDE,
        100,
      );
      return files.map((uri) => uri.toString());
    },
    selectPythonDocument: async (folder, uris) => {
      const selected = await vscode.window.showQuickPick(
        uris.map((uri) => {
          const resource = vscode.Uri.parse(uri);
          return {
            label: vscode.workspace.asRelativePath(resource, false),
            description: folder.name,
            uri,
          };
        }),
        { title: "Select Python file", placeHolder: "Choose file to analyze" },
      );
      return selected?.uri;
    },
  };
}

function invocationFrom(argument: unknown): CommandInvocation {
  if (argument instanceof vscode.Uri) {
    return { uri: argument.toString() };
  }
  if (typeof argument === "string") {
    return { uri: argument };
  }
  if (typeof argument !== "object" || argument === null) {
    return {};
  }
  const value = argument as Record<string, unknown>;
  const source = (typeof value.source === "object" && value.source !== null
    ? value.source
    : value) as Record<string, unknown>;
  if (typeof source.uri === "string"
    && typeof source.line === "number"
    && typeof source.character === "number") {
    return {
      uri: source.uri,
      source: { uri: source.uri, line: source.line, character: source.character },
    };
  }
  return typeof value.uri === "string" ? { uri: value.uri } : {};
}

function cursorFor(document: CommandDocument, invocation: CommandInvocation): vscode.Position | undefined {
  if (invocation.source?.uri === document.uri) {
    return new vscode.Position(invocation.source.line, invocation.source.character);
  }
  const editor = vscode.window.activeTextEditor;
  return editor?.document.uri.toString() === document.uri ? editor.selection.active : undefined;
}

function commandPayload(
  document: CommandDocument,
  command: StackemicDocumentCommandId,
  invocation: CommandInvocation,
): [Record<string, unknown>] {
  const payload: Record<string, unknown> = {
    uri: document.uri,
    text: document.text,
    path: document.path,
  };
  if (DOCUMENT_COMMANDS[command].requiresPosition) {
    const cursor = cursorFor(document, invocation);
    if (!cursor) {
      throw new StackemicCommandError(
        "ENDPOINT_POSITION_REQUIRED",
        "Place the cursor inside a Stackemic endpoint, then run this command again",
      );
    }
    payload.line = cursor.line;
    payload.character = cursor.character;
  }
  return [payload];
}

async function openSource(source: SourceLocation): Promise<void> {
  const document = await vscode.workspace.openTextDocument(vscode.Uri.parse(source.uri));
  const position = new vscode.Position(source.line, source.character);
  const editor = await vscode.window.showTextDocument(document, { preview: true });
  editor.selection = new vscode.Selection(position, position);
  editor.revealRange(new vscode.Range(position, position), vscode.TextEditorRevealType.InCenterIfOutsideViewport);
}

async function presentRoutes(result: RoutesCommandResult): Promise<void> {
  if (result.routes.length === 0) {
    await vscode.window.showInformationMessage("No Stackemic routes were found in this document");
    return;
  }
  const selected = await vscode.window.showQuickPick(
    result.routes.map((route) => ({
      label: `${route.httpMethod} ${route.path}`,
      description: `${route.owner}.${route.methodName}`,
      detail: `${route.health}${route.policies.length ? ` · ${route.policies.join(", ")}` : ""}`,
      route,
    })),
    { title: result.title, placeHolder: "Select route to open its source" },
  );
  if (selected) {
    await openSource(selected.route.source);
  }
}

async function openResultDocument(provider: ResultDocumentProvider, result: ResultDocument): Promise<void> {
  const uri = provider.createDocument(result);
  const document = await vscode.workspace.openTextDocument(uri);
  await vscode.languages.setTextDocumentLanguage(document, result.language);
  await vscode.window.showTextDocument(document, { preview: true });
}

function errorMessage(error: unknown): StackemicCommandError {
  if (error instanceof StackemicCommandError) {
    return error;
  }
  return new StackemicCommandError(
    "COMMAND_FAILED",
    error instanceof Error ? error.message : String(error),
  );
}

async function reportCommandError(
  command: string,
  error: unknown,
  invocation?: CommandInvocation,
): Promise<void> {
  const failure = errorMessage(error);
  getOutputChannel().error(`[stackemic] command ${command} failed [${failure.code}]: ${failure.message}`);
  const metadataMissing = failure.code === "STACKEMIC_METADATA_SOURCE_MISSING";
  const actions = metadataMissing
    ? ["Refresh Metadata", "Open Settings", "Show Output"]
    : ["Open Settings", "Show Output"];
  const selection = await vscode.window.showErrorMessage(
    `Stackemic: ${failure.message} (${failure.code})`,
    ...actions,
  );
  if (selection === "Refresh Metadata") {
    await vscode.commands.executeCommand("stackemic.refreshMetadata", invocation);
  } else if (selection === "Open Settings") {
    await vscode.commands.executeCommand("workbench.action.openSettings", "@ext:stackemic.stackemic");
  } else if (selection === "Show Output") {
    getOutputChannel().show(true);
  }
}

async function presentResult(
  result: SuccessfulCommandResult,
  sourceUri: string,
  provider: ResultDocumentProvider,
  hooks: CommandIntegrationHooks,
): Promise<void> {
  if (result.kind === "routes") {
    if (hooks.onRoutes) {
      await hooks.onRoutes(result, sourceUri);
    } else {
      await presentRoutes(result);
    }
    return;
  }
  if (result.kind === "refresh") {
    await hooks.onMetadataRefreshed?.(result, sourceUri);
    await vscode.window.showInformationMessage(result.message);
    return;
  }
  await openResultDocument(provider, resultDocument(result));
}

export function registerCommands(
  context: vscode.ExtensionContext,
  restartClient: (argument?: unknown) => Promise<void>,
  hooks: CommandIntegrationHooks = {},
): void {
  const provider = new ResultDocumentProvider();
  context.subscriptions.push(
    provider,
    vscode.workspace.registerTextDocumentContentProvider(RESULT_SCHEME, provider),
    vscode.workspace.onDidCloseTextDocument((document) => {
      if (document.uri.scheme === RESULT_SCHEME) {
        provider.closeDocument(document.uri);
      }
    }),
  );

  const execute = (command: StackemicDocumentCommandId) => async (argument?: unknown) => {
    const invocation = invocationFrom(argument);
    let sourceUri: string | undefined;
    try {
      await hooks.onCommandState?.({ command, phase: "running", uri: invocation.uri });
      const document = await resolveCommandDocument(targetHost(), invocation.uri);
      if (!document) {
        return undefined;
      }
      sourceUri = document.uri;
      const client = getClient(vscode.Uri.parse(document.uri));
      if (!client) {
        throw new StackemicCommandError(
          "LANGUAGE_SERVER_UNAVAILABLE",
          "No Stackemic language server is running for this workspace",
        );
      }
      const result = await executeTypedCommand(
        client,
        command,
        commandPayload(document, command, invocation),
      );
      await presentResult(result, document.uri, provider, hooks);
      await hooks.onCommandState?.({ command, phase: "succeeded", uri: document.uri });
      return result;
    } catch (error) {
      const failure = errorMessage(error);
      await hooks.onCommandState?.({ command, phase: "failed", uri: sourceUri ?? invocation.uri, error: failure });
      await hooks.onCommandError?.(failure, command);
      await reportCommandError(command, failure, invocation);
      return undefined;
    }
  };

  context.subscriptions.push(
    vscode.commands.registerCommand("stackemic.restartLanguageServer", async (argument?: unknown) => {
      try {
        await restartClient(argument);
      } catch (error) {
        await reportCommandError("stackemic.restartLanguageServer", error);
      }
    }),
    vscode.commands.registerCommand("stackemic.showOutput", () => getOutputChannel().show(true)),
    ...Object.keys(DOCUMENT_COMMANDS).map((command) => vscode.commands.registerCommand(
      command,
      execute(command as StackemicDocumentCommandId),
    )),
  );
}
