export type WorkspacePhase =
  | "empty"
  | "trust-required"
  | "dormant"
  | "preparing"
  | "starting"
  | "ready-source"
  | "ready-metadata"
  | "degraded"
  | "failed";

export interface WorkspaceViewModel {
  id: string;
  name: string;
  rootUri: string;
  phase: WorkspacePhase;
  application?: string;
  analysis?: string;
  python?: string;
  serverVersion?: string;
  error?: string;
}

export interface SourceLocation {
  uri: string;
  line: number;
  character: number;
}

export interface RouteViewModel {
  id: string;
  workspaceId: string;
  workspaceName: string;
  owner: string;
  method: string;
  httpMethod: string;
  path: string;
  source: SourceLocation;
  policies?: readonly string[];
  inactive?: boolean;
}

export interface ExplorerCommand {
  id: string;
  title: string;
  arguments?: readonly unknown[];
}

export interface ExplorerNode {
  id: string;
  label: string;
  description?: string;
  tooltip?: string;
  icon: string;
  contextValue: string;
  accessibilityLabel: string;
  command?: ExplorerCommand;
  source?: SourceLocation;
  children: ExplorerNode[];
}

function command(id: string, title: string, ...args: unknown[]): ExplorerCommand {
  return { id, title, ...(args.length ? { arguments: args } : {}) };
}

function leaf(
  id: string,
  label: string,
  options: Omit<ExplorerNode, "id" | "label" | "children">,
): ExplorerNode {
  return { id, label, ...options, children: [] };
}

const phasePresentation: Record<WorkspacePhase, { label: string; icon: string; accessibility: string }> = {
  empty: { label: "No workspace", icon: "folder-opened", accessibility: "no workspace folder" },
  "trust-required": { label: "Trust required", icon: "shield", accessibility: "Workspace Trust required" },
  dormant: { label: "Not enabled", icon: "circle-slash", accessibility: "Stackemic is not enabled" },
  preparing: { label: "Preparing", icon: "loading~spin", accessibility: "Stackemic is preparing" },
  starting: { label: "Starting", icon: "loading~spin", accessibility: "Stackemic is starting" },
  "ready-source": { label: "Source only", icon: "pass", accessibility: "Stackemic ready, source-only analysis" },
  "ready-metadata": { label: "Ready", icon: "pass", accessibility: "Stackemic ready with metadata" },
  degraded: { label: "Needs attention", icon: "warning", accessibility: "Stackemic is degraded" },
  failed: { label: "Failed", icon: "error", accessibility: "Stackemic failed" },
};

function actionNode(
  workspaceId: string,
  suffix: string,
  label: string,
  icon: string,
  action: ExplorerCommand,
  contextValue = "stackemic.action",
): ExplorerNode {
  return leaf(`${workspaceId}:${suffix}`, label, {
    icon,
    contextValue,
    accessibilityLabel: label,
    command: action,
  });
}

function detailNode(workspaceId: string, key: string, label: string, value: string, icon: string): ExplorerNode {
  return leaf(`${workspaceId}:${key}`, label, {
    description: value,
    tooltip: `${label}: ${value}`,
    icon,
    contextValue: "stackemic.workspaceDetail",
    accessibilityLabel: `${label}, ${value}`,
  });
}

function unavailableWorkspaceChildren(workspace: WorkspaceViewModel): ExplorerNode[] | undefined {
  if (workspace.phase === "trust-required") {
    return [
      actionNode(
        workspace.id,
        "trust",
        "Workspace Trust required",
        "shield",
        command("workbench.trust.manage", "Manage Workspace Trust"),
        "stackemic.trustRequired",
      ),
    ];
  }
  if (workspace.phase === "dormant") {
    return [
      actionNode(
        workspace.id,
        "enable",
        "Enable Stackemic",
        "play",
        command("stackemic.enableWorkspace", "Enable Stackemic", workspace.rootUri),
        "stackemic.dormant",
      ),
    ];
  }
  if (workspace.phase === "failed") {
    return [
      leaf(`${workspace.id}:error`, "Language server failed", {
        tooltip: workspace.error || "Stackemic language server failed to start",
        icon: "error",
        contextValue: "stackemic.error",
        accessibilityLabel: `Language server failed${workspace.error ? `, ${workspace.error}` : ""}`,
      }),
      actionNode(
        workspace.id,
        "retry",
        "Retry",
        "refresh",
        command("stackemic.restartLanguageServer", "Retry", workspace.rootUri),
      ),
      actionNode(
        workspace.id,
        "output",
        "Show diagnostic output",
        "output",
        command("stackemic.showOutput", "Show diagnostic output"),
      ),
    ];
  }
  return undefined;
}

export function buildWorkspaceTree(workspaces: readonly WorkspaceViewModel[]): ExplorerNode[] {
  if (!workspaces.length) {
    return [
      actionNode(
        "workspace",
        "open",
        "Open a workspace folder",
        "folder-opened",
        command("workbench.action.files.openFolder", "Open Folder"),
        "stackemic.emptyWorkspace",
      ),
    ];
  }

  return workspaces.map((workspace) => {
    const presentation = phasePresentation[workspace.phase];
    const unavailable = unavailableWorkspaceChildren(workspace);
    const children = unavailable || [];
    if (!unavailable) {
      if (workspace.application) {
        children.push(detailNode(workspace.id, "application", "Application", workspace.application, "symbol-module"));
      }
      children.push(
        detailNode(
          workspace.id,
          "analysis",
          "Analysis",
          workspace.analysis || (workspace.phase === "ready-metadata" ? "Metadata-backed" : "Source only"),
          "inspect",
        ),
      );
      if (workspace.python) {
        children.push(detailNode(workspace.id, "python", "Python", workspace.python, "terminal"));
      }
      if (workspace.serverVersion) {
        children.push(
          detailNode(workspace.id, "server", "Language server", workspace.serverVersion, "server-process"),
        );
      }
      children.push(
        actionNode(
          workspace.id,
          "refresh",
          "Refresh metadata",
          "refresh",
          command("stackemic.refreshMetadata", "Refresh metadata", workspace.rootUri),
        ),
        actionNode(
          workspace.id,
          "settings",
          "Workspace settings",
          "settings-gear",
          command("stackemic.openSettings", "Open workspace settings", workspace.rootUri),
        ),
      );
    }
    return {
      id: workspace.id,
      label: workspace.name,
      description: presentation.label,
      tooltip: workspace.error || `${workspace.name}: ${presentation.label}`,
      icon: presentation.icon,
      contextValue: `stackemic.workspace.${workspace.phase}`,
      accessibilityLabel: `${workspace.name}, ${presentation.accessibility}`,
      children,
    };
  });
}

function routeIcon(method: string): string {
  const normalized = method.toUpperCase();
  if (normalized === "GET") return "arrow-down";
  if (normalized === "POST") return "add";
  if (normalized === "PUT" || normalized === "PATCH") return "edit";
  if (normalized === "DELETE") return "trash";
  return "symbol-method";
}

function routeNode(route: RouteViewModel): ExplorerNode {
  const policies = route.policies?.length ? `\nPolicies: ${route.policies.join(", ")}` : "";
  const inactive = route.inactive ? "\nInactive route" : "";
  return leaf(`route:${route.workspaceId}:${route.id}`, `${route.httpMethod.toUpperCase()} ${route.path}`, {
    description: route.method,
    tooltip: `${route.httpMethod.toUpperCase()} ${route.path}\n${route.owner}.${route.method}${policies}${inactive}`,
    icon: route.inactive ? "circle-slash" : routeIcon(route.httpMethod),
    contextValue: route.inactive ? "stackemic.route.inactive" : "stackemic.route",
    accessibilityLabel: `${route.httpMethod.toUpperCase()} ${route.path}, ${route.owner}.${route.method}${route.inactive ? ", inactive" : ""}`,
    command: command("stackemic.openSource", "Open source", route.source),
    source: route.source,
  });
}

function routesUnavailable(workspaces: readonly WorkspaceViewModel[]): ExplorerNode[] | undefined {
  if (!workspaces.length) {
    return [
      actionNode(
        "routes",
        "open",
        "Open a workspace folder to inspect routes",
        "folder-opened",
        command("workbench.action.files.openFolder", "Open Folder"),
        "stackemic.routesEmptyWorkspace",
      ),
    ];
  }
  const trustRequired = workspaces.some((workspace) => workspace.phase === "trust-required");
  if (trustRequired) {
    return [
      actionNode(
        "routes",
        "trust",
        "Workspace Trust required",
        "shield",
        command("workbench.trust.manage", "Manage Workspace Trust"),
        "stackemic.trustRequired",
      ),
    ];
  }
  if (workspaces.every((workspace) => workspace.phase === "dormant")) {
    return [
      actionNode(
        "routes",
        "enable",
        "Enable Stackemic to inspect routes",
        "play",
        command("stackemic.enableWorkspace", "Enable Stackemic"),
        "stackemic.dormant",
      ),
    ];
  }
  const failure = workspaces.find((workspace) => workspace.phase === "failed");
  if (failure) {
    const node = actionNode(
      "routes",
      "failed",
      "Routes unavailable",
      "error",
      command("stackemic.showOutput", "Show diagnostic output"),
      "stackemic.error",
    );
    node.tooltip = failure.error || "Stackemic language server failed";
    return [node];
  }
  return undefined;
}

export function buildRouteTree(
  workspaces: readonly WorkspaceViewModel[],
  routes: readonly RouteViewModel[],
): ExplorerNode[] {
  const unavailable = routesUnavailable(workspaces);
  if (unavailable) return unavailable;
  if (!routes.length) {
    return [
      actionNode(
        "routes",
        "empty",
        "No Stackemic routes found",
        "list-tree",
        command("stackemic.refreshMetadata", "Refresh metadata"),
        "stackemic.routesEmpty",
      ),
    ];
  }

  const nodes: ExplorerNode[] = [];
  for (const workspace of workspaces) {
    const workspaceRoutes = routes.filter((route) => route.workspaceId === workspace.id);
    if (!workspaceRoutes.length) continue;
    const owners = [...new Set(workspaceRoutes.map((route) => route.owner))].sort();
    nodes.push({
        id: `routes:${workspace.id}`,
        label: workspace.name,
        description: `${workspaceRoutes.length} route${workspaceRoutes.length === 1 ? "" : "s"}`,
        tooltip: `Stackemic routes in ${workspace.name}`,
        icon: "root-folder",
        contextValue: "stackemic.routeWorkspace",
        accessibilityLabel: `${workspace.name}, ${workspaceRoutes.length} Stackemic route${workspaceRoutes.length === 1 ? "" : "s"}`,
        children: owners.map((owner) => {
          const ownerRoutes = workspaceRoutes.filter((route) => route.owner === owner);
          return {
            id: `routes:${workspace.id}:${owner}`,
            label: owner,
            description: `${ownerRoutes.length}`,
            tooltip: `${ownerRoutes.length} route${ownerRoutes.length === 1 ? "" : "s"} owned by ${owner}`,
            icon: "symbol-class",
            contextValue: "stackemic.routeOwner",
            accessibilityLabel: `${owner}, ${ownerRoutes.length} route${ownerRoutes.length === 1 ? "" : "s"}`,
            children: ownerRoutes
              .slice()
              .sort((left, right) => left.path.localeCompare(right.path) || left.httpMethod.localeCompare(right.httpMethod))
              .map(routeNode),
          } satisfies ExplorerNode;
        }),
      } satisfies ExplorerNode);
  }
  return nodes;
}
