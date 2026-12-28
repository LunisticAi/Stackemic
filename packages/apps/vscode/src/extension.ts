import * as vscode from "vscode";
import { registerCommands } from "./commands";
import type { RoutesCommandResult, SourceLocation } from "./commandResults";
import { graphStatusView, type GraphStatus } from "./graphStatus";
import {
  getOutputChannel,
  getRuntimeStates,
  onDidChangeGraphStatus,
  onDidChangeRuntimeState,
  removeClient,
  restartClient,
  startClient,
  stopClient,
  stopClients,
} from "./server";
import { registerStackemicViews, type StackemicViews } from "./views";
import type { RouteViewModel, WorkspacePhase, WorkspaceViewModel } from "./viewsModel";
import {
  findStackemicProject,
  type ProjectSearchEntryType,
  type ProjectSearchIO,
  workspaceIsEnabled,
  type WorkspaceEnablementMode,
} from "./workspaceDetection";
import { WorkspaceTrustController } from "./workspaceTrust";

const eligibleWorkspaces = new Map<string, boolean>();
const routesByWorkspace = new Map<string, RouteViewModel[]>();
const graphStates = new Map<string, GraphStatus>();
let views: StackemicViews | undefined;
let status: vscode.StatusBarItem | undefined;
let trustController: WorkspaceTrustController | null = null;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function folderKey(folder: vscode.WorkspaceFolder): string {
  return folder.uri.toString();
}

function folderFromUri(uri: vscode.Uri): vscode.WorkspaceFolder | undefined {
  return (
    vscode.workspace.workspaceFolders?.find((folder) => folder.uri.toString() === uri.toString()) ??
    vscode.workspace.getWorkspaceFolder(uri)
  );
}

function argumentUri(argument: unknown): vscode.Uri | undefined {
  if (argument instanceof vscode.Uri) {
    return argument;
  }
  if (typeof argument === "string") {
    return vscode.Uri.parse(argument);
  }
  if (typeof argument !== "object" || argument === null) {
    return undefined;
  }
  const value = argument as Record<string, unknown>;
  const source =
    typeof value.source === "object" && value.source !== null
      ? (value.source as Record<string, unknown>)
      : value;
  return typeof source.uri === "string" ? vscode.Uri.parse(source.uri) : undefined;
}

async function chooseFolder(argument?: unknown): Promise<vscode.WorkspaceFolder | undefined> {
  const requested = argumentUri(argument);
  if (requested) {
    const folder = folderFromUri(requested);
    if (folder) {
      return folder;
    }
  }
  const active = vscode.window.activeTextEditor?.document.uri;
  if (active) {
    const folder = folderFromUri(active);
    if (folder) {
      return folder;
    }
  }
  const folders = vscode.workspace.workspaceFolders ?? [];
  if (folders.length < 2) {
    return folders[0];
  }
  const selected = await vscode.window.showQuickPick(
    folders.map((folder) => ({
      label: folder.name,
      description: folder.uri.fsPath,
      folder,
    })),
    { title: "Select Stackemic workspace" },
  );
  return selected?.folder;
}


function entryType(type: vscode.FileType): ProjectSearchEntryType {
  if (type & vscode.FileType.SymbolicLink) {
    return "other";
  }
  if (type === vscode.FileType.Directory) {
    return "directory";
  }
  return type === vscode.FileType.File ? "file" : "other";
}

function folderSearchIO(folder: vscode.WorkspaceFolder): ProjectSearchIO {
  const resolve = (relativePath: string) =>
    relativePath ? vscode.Uri.joinPath(folder.uri, ...relativePath.split("/")) : folder.uri;
  return {
    async readDirectory(relativePath) {
      const entries = await vscode.workspace.fs.readDirectory(resolve(relativePath));
      return entries.map(([name, type]) => [name, entryType(type)]);
    },
    async readFile(relativePath) {
      return new TextDecoder().decode(await vscode.workspace.fs.readFile(resolve(relativePath)));
    },
  };
}

/** Returns the project root for the language server, or `undefined` when the folder stays dormant. */
async function detectWorkspace(folder: vscode.WorkspaceFolder): Promise<vscode.Uri | undefined> {
  const configuration = vscode.workspace.getConfiguration("stackemic", folder.uri);
  const mode = configuration.get<WorkspaceEnablementMode>("enabled") ?? "auto";
  const project = mode === "off" ? undefined : await findStackemicProject(folderSearchIO(folder));
  const enabled = workspaceIsEnabled(
    mode,
    {
      metadataModule: configuration.get<string>("metadata.module"),
      metadataArtifactsPath: configuration.get<string>("metadata.artifactsPath"),
    },
    project,
  );
  eligibleWorkspaces.set(folderKey(folder), enabled);
  if (!enabled) {
    return undefined;
  }
  const projectRoot = project
    ? vscode.Uri.joinPath(folder.uri, ...project.split("/"))
    : folder.uri;
  getOutputChannel().info(`[stackemic] ${folder.name} uses project root ${projectRoot.fsPath}`);
  return projectRoot;
}

function phaseFor(folder: vscode.WorkspaceFolder): WorkspacePhase {
  if (!vscode.workspace.isTrusted) {
    return "trust-required";
  }
  if (!eligibleWorkspaces.get(folderKey(folder))) {
    return "dormant";
  }
  const runtime = getRuntimeStates().find((item) => item.key === folderKey(folder));
  if (!runtime || runtime.phase === "stopped" || runtime.phase === "stopping") {
    return "preparing";
  }
  if (runtime.phase === "starting") {
    return "starting";
  }
  if (runtime.phase === "failed") {
    return "failed";
  }
  const graph = graphStates.get(folderKey(folder));
  return graphStatusView(graph ? [graph] : []).phase;
}

function workspaceModels(): WorkspaceViewModel[] {
  return (vscode.workspace.workspaceFolders ?? []).map((folder) => {
    const runtime = getRuntimeStates().find((item) => item.key === folderKey(folder));
    const phase = phaseFor(folder);
    const module = vscode.workspace.isTrusted
      ? vscode.workspace
          .getConfiguration("stackemic", folder.uri)
          .get<string>("metadata.module")
          ?.trim()
      : undefined;
    return {
      id: folderKey(folder),
      name: folder.name,
      rootUri: folder.uri.toString(),
      phase,
      ...(module ? { application: module } : {}),
      analysis: phase === "ready-metadata" ? "Metadata-backed" : "Source only",
      ...(runtime?.error ? { error: runtime.error } : {}),
    };
  });
}

function allRoutes(): RouteViewModel[] {
  return [...routesByWorkspace.values()].flat();
}

function updateInterface(): void {
  const workspaces = workspaceModels();
  const routes = allRoutes();
  views?.update(workspaces, routes);
  const ready = workspaces.some(
    (workspace) => workspace.phase === "ready-source" || workspace.phase === "ready-metadata",
  );
  const enabled = workspaces.some((workspace) => workspace.phase !== "dormant");
  void vscode.commands.executeCommand("setContext", "stackemic.hasWorkspace", workspaces.length > 0);
  void vscode.commands.executeCommand("setContext", "stackemic.ready", ready);
  void vscode.commands.executeCommand("setContext", "stackemic.enabled", enabled);

  if (!status) {
    return;
  }
  if (!workspaces.length) {
    status.text = "$(circle-slash) Stackemic";
    status.tooltip = "Open a workspace folder to use Stackemic";
  } else if (workspaces.some((workspace) => workspace.phase === "failed")) {
    status.text = "$(error) Stackemic";
    status.tooltip = workspaces.map((workspace) => `${workspace.name}: ${workspace.phase}`).join("\n");
  } else if (!vscode.workspace.isTrusted) {
    status.text = "$(shield) Stackemic";
    status.tooltip = "Workspace Trust is required";
  } else if (workspaces.some((workspace) => ["preparing", "starting"].includes(workspace.phase))) {
    status.text = "$(sync~spin) Stackemic";
    status.tooltip = "Stackemic language server is starting";
  } else if (ready) {
    const view = graphStatusView(
      workspaces
        .map((workspace) => graphStates.get(workspace.id))
        .filter((graph): graph is GraphStatus => graph !== undefined),
    );
    status.text = view.text;
    status.tooltip = view.tooltip;
  } else {
    status.text = "$(circle-slash) Stackemic";
    status.tooltip = "No Stackemic workspace detected";
  }
}

async function reportStartupFailure(folder: vscode.WorkspaceFolder, error: unknown): Promise<void> {
  const output = getOutputChannel();
  const message = errorMessage(error);
  output.error(`[stackemic] ${folder.name} failed to start: ${message}`);
  const selection = await vscode.window.showErrorMessage(
    `Stackemic failed to start in ${folder.name}: ${message}`,
    "Retry",
    "Show Output",
  );
  if (selection === "Retry") {
    await restartFolder(folder);
  } else if (selection === "Show Output") {
    output.show(true);
  }
}

async function startFolder(
  context: vscode.ExtensionContext,
  folder: vscode.WorkspaceFolder,
  restart: boolean,
): Promise<void> {
  if (!vscode.workspace.isTrusted) {
    updateInterface();
    return;
  }
  const projectRoot = await detectWorkspace(folder);
  if (!projectRoot) {
    await stopClient(folder);
    routesByWorkspace.delete(folderKey(folder));
    updateInterface();
    return;
  }
  updateInterface();
  try {
    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Window,
        title: `Stackemic: Starting ${folder.name}`,
      },
      () =>
        restart
          ? restartClient(context, folder, projectRoot)
          : startClient(context, folder, projectRoot),
    );
  } catch (error) {
    await reportStartupFailure(folder, error);
  } finally {
    updateInterface();
  }
}

async function restartFolder(folder: vscode.WorkspaceFolder): Promise<void> {
  const extension = activeContext;
  if (!extension) {
    return;
  }
  await startFolder(extension, folder, true);
}

async function openSource(source: SourceLocation): Promise<void> {
  const document = await vscode.workspace.openTextDocument(vscode.Uri.parse(source.uri));
  const position = new vscode.Position(source.line, source.character);
  const editor = await vscode.window.showTextDocument(document, { preview: true });
  editor.selection = new vscode.Selection(position, position);
  editor.revealRange(
    new vscode.Range(position, position),
    vscode.TextEditorRevealType.InCenterIfOutsideViewport,
  );
}

function acceptRoutes(result: RoutesCommandResult, sourceUri: string): void {
  const folder = folderFromUri(vscode.Uri.parse(sourceUri));
  if (!folder) {
    return;
  }
  const retained = (routesByWorkspace.get(folderKey(folder)) ?? []).filter(
    (route) => route.source.uri !== sourceUri,
  );
  routesByWorkspace.set(
    folderKey(folder),
    [
      ...retained,
      ...result.routes.map((route) => ({
        id: route.id,
        workspaceId: folderKey(folder),
        workspaceName: folder.name,
        owner: route.owner,
        method: route.methodName,
        httpMethod: route.httpMethod,
        path: route.path,
        source: route.source,
        policies: route.policies,
        inactive: route.health !== "active",
      })),
    ],
  );
  updateInterface();
  void vscode.commands.executeCommand("workbench.view.extension.stackemic");
}

async function showStatus(): Promise<void> {
  const folder = await chooseFolder();
  if (!folder) {
    return;
  }
  const phase = phaseFor(folder);
  const selected = await vscode.window.showQuickPick(
    [
      { label: "$(refresh) Restart language server", action: "restart" },
      { label: "$(settings-gear) Open Stackemic settings", action: "settings" },
      { label: "$(output) Show diagnostic output", action: "output" },
    ],
    { title: `${folder.name}: ${phase}` },
  );
  if (selected?.action === "restart") {
    await restartFolder(folder);
  } else if (selected?.action === "settings") {
    await vscode.commands.executeCommand("workbench.action.openSettings", "@ext:stackemic.stackemic");
  } else if (selected?.action === "output") {
    getOutputChannel().show(true);
  }
}

let activeContext: vscode.ExtensionContext | undefined;

export async function activate(context: vscode.ExtensionContext): Promise<void> {
  activeContext = context;
  const output = getOutputChannel();
  views = registerStackemicViews(context);
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
  status.command = "stackemic.showStatus";
  status.show();
  context.subscriptions.push(
    status,
    onDidChangeRuntimeState(updateInterface),
    onDidChangeGraphStatus(({ key, status: graph }) => {
      graphStates.set(key, graph);
      updateInterface();
    }),
  );

  registerCommands(
    context,
    async (argument) => {
      const folder = await chooseFolder(argument);
      if (folder) {
        await restartFolder(folder);
      }
    },
    {
      onRoutes: acceptRoutes,
      onMetadataRefreshed: async (_result, sourceUri) => {
        await vscode.commands.executeCommand("stackemic.showRoutes", vscode.Uri.parse(sourceUri));
      },
      onCommandState: updateInterface,
    },
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("stackemic.openSource", openSource),
    vscode.commands.registerCommand("stackemic.showStatus", showStatus),
    vscode.commands.registerCommand("stackemic.openSettings", async () => {
      await vscode.commands.executeCommand("workbench.action.openSettings", "@ext:stackemic.stackemic");
    }),
    vscode.commands.registerCommand("stackemic.enableWorkspace", async (argument?: unknown) => {
      const folder = await chooseFolder(argument);
      if (!folder) {
        return;
      }
      await vscode.workspace
        .getConfiguration("stackemic", folder.uri)
        .update("enabled", "on", vscode.ConfigurationTarget.WorkspaceFolder);
    }),
    vscode.workspace.onDidChangeWorkspaceFolders((event) => {
      for (const folder of event.removed) {
        eligibleWorkspaces.delete(folderKey(folder));
        routesByWorkspace.delete(folderKey(folder));
        graphStates.delete(folderKey(folder));
        void removeClient(folder);
      }
      if (vscode.workspace.isTrusted) {
        void Promise.allSettled(event.added.map((folder) => startFolder(context, folder, false)));
      }
      updateInterface();
    }),
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (!vscode.workspace.isTrusted) {
        return;
      }
      const affected = (vscode.workspace.workspaceFolders ?? []).filter((folder) =>
        event.affectsConfiguration("stackemic", folder.uri),
      );
      void Promise.allSettled(affected.map((folder) => startFolder(context, folder, true)));
    }),
  );

  const folders = vscode.workspace.workspaceFolders ?? [];
  output.info(`[stackemic] extension activated for ${folders.length} workspace folder(s)`);
  updateInterface();
  trustController = new WorkspaceTrustController(
    () => vscode.workspace.isTrusted,
    (listener) => vscode.workspace.onDidGrantWorkspaceTrust(listener),
    async () => {
      await Promise.allSettled(
        (vscode.workspace.workspaceFolders ?? []).map((folder) =>
          startFolder(context, folder, false),
        ),
      );
    },
    stopClients,
    (error) => {
      output.error(`[stackemic] language servers failed to start: ${errorMessage(error)}`);
    },
  );
  trustController.activate();
  if (!vscode.workspace.isTrusted) {
    output.info("[stackemic] language servers deferred until Workspace Trust is granted");
  }
}

export async function deactivate(): Promise<void> {
  await trustController?.deactivate();
  trustController = null;
  activeContext = undefined;
  views = undefined;
  status = undefined;
  eligibleWorkspaces.clear();
  routesByWorkspace.clear();
  graphStates.clear();
}
