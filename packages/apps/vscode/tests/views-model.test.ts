import assert from "node:assert/strict";
import test from "node:test";
import {
  buildRouteTree,
  buildWorkspaceTree,
  type RouteViewModel,
  type WorkspaceViewModel,
} from "../src/viewsModel";

const readyWorkspace: WorkspaceViewModel = {
  id: "file:///work/shop",
  name: "shop-api",
  rootUri: "file:///work/shop",
  phase: "ready-metadata",
  application: "shop.app",
  analysis: "Metadata-backed",
  python: "3.14",
  serverVersion: "0.3.0",
};

test("workspace tree exposes readable runtime state and controls", () => {
  const [workspace] = buildWorkspaceTree([readyWorkspace]);

  assert.equal(workspace.label, "shop-api");
  assert.equal(workspace.description, "Ready");
  assert.equal(workspace.icon, "pass");
  assert.equal(workspace.accessibilityLabel, "shop-api, Stackemic ready with metadata");
  assert.deepEqual(
    workspace.children.map((child) => [child.label, child.description]),
    [
      ["Application", "shop.app"],
      ["Analysis", "Metadata-backed"],
      ["Python", "3.14"],
      ["Language server", "0.3.0"],
      ["Refresh metadata", undefined],
      ["Workspace settings", undefined],
    ],
  );
});

test("workspace tree gives useful empty, trust, and failure actions", () => {
  assert.equal(buildWorkspaceTree([])[0].command?.id, "workbench.action.files.openFolder");

  const trust = buildWorkspaceTree([
    { ...readyWorkspace, phase: "trust-required", application: undefined },
  ])[0];
  assert.equal(trust.children[0].label, "Workspace Trust required");
  assert.equal(trust.children[0].command?.id, "workbench.trust.manage");

  const failure = buildWorkspaceTree([
    { ...readyWorkspace, phase: "failed", error: "Python 3.14 was not found" },
  ])[0];
  assert.equal(failure.description, "Failed");
  assert.equal(failure.children[0].tooltip, "Python 3.14 was not found");
  assert.deepEqual(
    failure.children.slice(1).map((node) => node.command?.id),
    ["stackemic.restartLanguageServer", "stackemic.showOutput"],
  );
});

test("route tree groups routes and opens exact source", () => {
  const routes: RouteViewModel[] = [
    {
      id: "users.list",
      workspaceId: readyWorkspace.id,
      workspaceName: readyWorkspace.name,
      owner: "Users",
      method: "list",
      httpMethod: "GET",
      path: "/users",
      source: { uri: "file:///work/shop/users.py", line: 20, character: 4 },
      policies: ["authenticated"],
    },
    {
      id: "users.create",
      workspaceId: readyWorkspace.id,
      workspaceName: readyWorkspace.name,
      owner: "Users",
      method: "create",
      httpMethod: "POST",
      path: "/users",
      source: { uri: "file:///work/shop/users.py", line: 30, character: 4 },
    },
  ];

  const [workspace] = buildRouteTree([readyWorkspace], routes);
  const [owner] = workspace.children;
  const [get, post] = owner.children;

  assert.equal(workspace.label, "shop-api");
  assert.equal(owner.label, "Users");
  assert.deepEqual([get.label, get.description], ["GET /users", "list"]);
  assert.deepEqual(get.command, {
    id: "stackemic.openSource",
    title: "Open source",
    arguments: [routes[0].source],
  });
  assert.deepEqual(get.source, routes[0].source);
  assert.equal(get.tooltip, "GET /users\nUsers.list\nPolicies: authenticated");
  assert.deepEqual([get.icon, post.icon], ["arrow-down", "add"]);
});

test("route tree explains unavailable routes instead of showing a blank view", () => {
  const trust = buildRouteTree(
    [{ ...readyWorkspace, phase: "trust-required" }],
    [],
  );
  assert.equal(trust[0].label, "Workspace Trust required");
  assert.equal(trust[0].command?.id, "workbench.trust.manage");

  const empty = buildRouteTree([readyWorkspace], []);
  assert.equal(empty[0].label, "No Stackemic routes found");
  assert.equal(empty[0].command?.id, "stackemic.refreshMetadata");

  const failed = buildRouteTree([{ ...readyWorkspace, phase: "failed", error: "bad import" }], []);
  assert.equal(failed[0].label, "Routes unavailable");
  assert.equal(failed[0].tooltip, "bad import");
  assert.equal(failed[0].command?.id, "stackemic.showOutput");

  const dormant = buildRouteTree([{ ...readyWorkspace, phase: "dormant" }], []);
  assert.equal(dormant[0].label, "Enable Stackemic to inspect routes");
  assert.equal(dormant[0].command?.id, "stackemic.enableWorkspace");
});
