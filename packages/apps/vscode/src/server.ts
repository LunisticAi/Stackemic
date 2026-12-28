import * as vscode from "vscode";
import {
  LanguageClient,
  LanguageClientOptions,
  State,
} from "vscode-languageclient/node";
import { GRAPH_STATUS_NOTIFICATION, type GraphStatus } from "./graphStatus";
import { StackemicLanguageClient } from "./languageClient";
import path from "node:path";
import { buildRuntimeArgs, StackemicServerSettings } from "./serverConfig";
import { prepareServerEnvironment } from "./serverPrepare";
import { WorkspaceRuntimeRegistry } from "./runtimeState";
import type {
  ObservedClientPhase,
  WorkspaceRuntimeAdapter,
  WorkspaceRuntimeEvent,
  WorkspaceRuntimeSnapshot,
} from "./runtimeState";

const outputChannel = vscode.window.createOutputChannel("Stackemic LSP", {
  log: true,
});
const runtimes = new WorkspaceRuntimeRegistry<LanguageClient>();
const projectRoots = new Map<string, vscode.Uri>();
const runtimeStateEmitter = new vscode.EventEmitter<WorkspaceRuntimeEvent>();
const graphStatusEmitter = new vscode.EventEmitter<{ key: string; status: GraphStatus }>();
runtimes.onDidChange((event) => runtimeStateEmitter.fire(event));

const SERVER_LAUNCHER = "serverLauncher.js";

function bundledLauncherPath(context: vscode.ExtensionContext): string {
  return context.asAbsolutePath(path.join("dist", SERVER_LAUNCHER));
}

function settingsFor(
  folder: vscode.WorkspaceFolder,
): StackemicServerSettings & { bootstrapPython: string } {
  const config = vscode.workspace.getConfiguration("stackemic", folder.uri);
  return {
    bootstrapPython: config.get<string>("server.bootstrapPython") || "",
    extraArgs: config.get<string[]>("lsp.args") || [],
    metadataModule: config.get<string>("metadata.module") || "",
    metadataImportPaths: config.get<string[]>("metadata.importPaths") || [],
    metadataSymbol: config.get<string>("metadata.symbol") || "app",
    metadataTimeoutMs: config.get<number>("metadata.timeoutMs") || 10_000,
    metadataArtifactsPath: config.get<string>("metadata.artifactsPath") || "",
    metadataPython: config.get<string>("metadata.python") || "",
  };
}

function projectRootFor(folder: vscode.WorkspaceFolder): vscode.Uri {
  const projectRoot = projectRoots.get(folder.uri.toString());
  if (!projectRoot) {
    throw new Error(`No Stackemic project root is set for ${folder.name}`);
  }
  return projectRoot;
}

function launcherOptions(
  context: vscode.ExtensionContext,
  folder: vscode.WorkspaceFolder,
): string[] {
  const bootstrapPython = settingsFor(folder).bootstrapPython;
  return [
    bundledLauncherPath(context),
    "--extension-dir",
    context.extensionPath,
    "--storage-dir",
    context.globalStorageUri.fsPath,
    ...(bootstrapPython ? ["--bootstrap-python", bootstrapPython] : []),
  ];
}

/**
 * Creates or reuses the server environment before the language client starts, so a
 * setup failure fails this start once instead of exhausting the client's restarts.
 */
async function prepareServer(
  context: vscode.ExtensionContext,
  folder: vscode.WorkspaceFolder,
): Promise<void> {
  const python = await prepareServerEnvironment(
    process.execPath,
    [...launcherOptions(context, folder), "--prepare"],
    { cwd: projectRootFor(folder).fsPath },
  );
  outputChannel.info(`[stackemic] ${folder.name} server environment ready: ${python}`);
}

function createServerClient(
  context: vscode.ExtensionContext,
  folder: vscode.WorkspaceFolder,
): LanguageClient {
  if (!vscode.workspace.isTrusted) {
    throw new Error("Stackemic language server requires Workspace Trust");
  }
  const projectRoot = projectRootFor(folder);
  const settings = settingsFor(folder);
  const runtimeArgs = [...buildRuntimeArgs(projectRoot.fsPath, settings), "--workspace-trusted"];

  const launcherArgs = [...launcherOptions(context, folder), "--", ...runtimeArgs];

  const serverOptions = {
    run: {
      command: process.execPath,
      args: launcherArgs,
      options: {
        cwd: projectRoot.fsPath,
      },
    },
    debug: {
      command: process.execPath,
      args: launcherArgs,
      options: {
        cwd: projectRoot.fsPath,
      },
    },
  };

  const clientOptions: LanguageClientOptions = {
    documentSelector: [
      {
        scheme: "file",
        language: "python",
        pattern: { baseUri: projectRoot.toString(), pattern: "**/*.py" },
      },
    ],
    outputChannel,
    workspaceFolder: folder,
  };

  return new StackemicLanguageClient(
    `stackemic-lsp:${folder.uri.toString()}`,
    `Stackemic Language Server (${folder.name})`,
    serverOptions,
    clientOptions,
  );
}

function observedClientPhase(state: State): ObservedClientPhase {
  switch (state) {
    case State.Starting:
      return "starting";
    case State.Running:
      return "running";
    case State.StartFailed:
      return "failed";
    case State.Stopped:
      return "stopped";
  }
}

function runtimeFor(
  context: vscode.ExtensionContext,
  folder: vscode.WorkspaceFolder,
) {
  const key = folder.uri.toString();
  const adapter: WorkspaceRuntimeAdapter<LanguageClient> = {
    create: () => createServerClient(context, folder),
    start: async (client) => {
      await prepareServer(context, folder);
      client.onNotification(GRAPH_STATUS_NOTIFICATION, (status: GraphStatus) =>
        graphStatusEmitter.fire({ key, status }),
      );
      await client.start();
    },
    stop: (client) => client.stop(),
    observe: (client, listener) =>
      client.onDidChangeState(({ newState }) => {
        listener(observedClientPhase(newState));
      }),
  };
  return runtimes.register(key, folder.name, adapter);
}

/** The app graph state of a workspace folder, as its language server reports it. */
export function onDidChangeGraphStatus(
  listener: (event: { key: string; status: GraphStatus }) => void,
): vscode.Disposable {
  return graphStatusEmitter.event(listener);
}

export function onDidChangeRuntimeState(
  listener: (event: WorkspaceRuntimeEvent) => void,
): vscode.Disposable {
  return runtimeStateEmitter.event(listener);
}

export function getRuntimeStates(): ReadonlyArray<WorkspaceRuntimeSnapshot> {
  return runtimes.snapshots();
}

/** Starts the language server of a workspace folder for the Stackemic project at `projectRoot`. */
export async function startClient(
  context: vscode.ExtensionContext,
  folder: vscode.WorkspaceFolder,
  projectRoot: vscode.Uri,
): Promise<WorkspaceRuntimeSnapshot> {
  if (!vscode.workspace.isTrusted) {
    throw new Error("Stackemic language server requires Workspace Trust");
  }
  projectRoots.set(folder.uri.toString(), projectRoot);
  return runtimeFor(context, folder).start();
}

export async function stopClient(
  folder: vscode.WorkspaceFolder,
): Promise<WorkspaceRuntimeSnapshot> {
  const runtime = runtimes.get(folder.uri.toString());
  return runtime
    ? runtime.stop()
    : {
        key: folder.uri.toString(),
        name: folder.name,
        phase: "stopped",
        revision: 0,
      };
}

export async function removeClient(folder: vscode.WorkspaceFolder): Promise<void> {
  projectRoots.delete(folder.uri.toString());
  await runtimes.remove(folder.uri.toString());
}

export async function restartClient(
  context: vscode.ExtensionContext,
  folder: vscode.WorkspaceFolder,
  projectRoot: vscode.Uri,
): Promise<WorkspaceRuntimeSnapshot> {
  if (!vscode.workspace.isTrusted) {
    throw new Error("Stackemic language server requires Workspace Trust");
  }
  projectRoots.set(folder.uri.toString(), projectRoot);
  return runtimeFor(context, folder).restart();
}

export async function stopClients(): Promise<void> {
  await runtimes.stopAll();
}

export function getClient(uri?: vscode.Uri): LanguageClient | undefined {
  if (uri) {
    const folder = vscode.workspace.getWorkspaceFolder(uri);
    return folder
      ? runtimes.get(folder.uri.toString())?.activeClient
      : undefined;
  }
  const active = runtimes
    .snapshots()
    .filter((snapshot) => snapshot.phase === "running")
    .map((snapshot) => runtimes.get(snapshot.key)?.activeClient)
    .filter((client): client is LanguageClient => client !== undefined);
  return active.length === 1 ? active[0] : undefined;
}

export function getOutputChannel() {
  return outputChannel;
}
