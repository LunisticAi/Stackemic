import * as vscode from "vscode";
import {
  buildRouteTree,
  buildWorkspaceTree,
  type ExplorerNode,
  type RouteViewModel,
  type WorkspaceViewModel,
} from "./viewsModel";

class StackemicTreeDataProvider implements vscode.TreeDataProvider<ExplorerNode>, vscode.Disposable {
  private readonly changed = new vscode.EventEmitter<ExplorerNode | undefined>();
  readonly onDidChangeTreeData = this.changed.event;

  constructor(private nodes: ExplorerNode[]) {}

  replace(nodes: ExplorerNode[]): void {
    this.nodes = nodes;
    this.changed.fire(undefined);
  }

  getTreeItem(node: ExplorerNode): vscode.TreeItem {
    const item = new vscode.TreeItem(
      node.label,
      node.children.length
        ? vscode.TreeItemCollapsibleState.Expanded
        : vscode.TreeItemCollapsibleState.None,
    );
    item.id = node.id;
    item.description = node.description;
    item.tooltip = node.tooltip;
    item.iconPath = new vscode.ThemeIcon(node.icon);
    item.contextValue = node.contextValue;
    item.accessibilityInformation = {
      label: node.accessibilityLabel,
      role: "treeitem",
    };
    if (node.command) {
      item.command = {
        command: node.command.id,
        title: node.command.title,
        arguments: node.command.arguments ? [...node.command.arguments] : undefined,
      };
    }
    return item;
  }

  getChildren(node?: ExplorerNode): ExplorerNode[] {
    return node ? node.children : this.nodes;
  }

  dispose(): void {
    this.changed.dispose();
  }
}

export interface StackemicViews extends vscode.Disposable {
  update(workspaces: readonly WorkspaceViewModel[], routes: readonly RouteViewModel[]): void;
}

export function registerStackemicViews(context: vscode.ExtensionContext): StackemicViews {
  const workspaceProvider = new StackemicTreeDataProvider(buildWorkspaceTree([]));
  const routeProvider = new StackemicTreeDataProvider(buildRouteTree([], []));
  const workspaceView = vscode.window.createTreeView("stackemic.workspaceStatus", {
    treeDataProvider: workspaceProvider,
    showCollapseAll: true,
  });
  const routeView = vscode.window.createTreeView("stackemic.routes", {
    treeDataProvider: routeProvider,
    showCollapseAll: true,
  });

  const controller: StackemicViews = {
    update(workspaces, routes): void {
      workspaceProvider.replace(buildWorkspaceTree(workspaces));
      routeProvider.replace(buildRouteTree(workspaces, routes));
      workspaceView.description = `${workspaces.length || 0} workspace${workspaces.length === 1 ? "" : "s"}`;
      routeView.description = `${routes.length || 0} route${routes.length === 1 ? "" : "s"}`;
    },
    dispose(): void {
      routeView.dispose();
      workspaceView.dispose();
      routeProvider.dispose();
      workspaceProvider.dispose();
    },
  };
  context.subscriptions.push(controller);
  return controller;
}
