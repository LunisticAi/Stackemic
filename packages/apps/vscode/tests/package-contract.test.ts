import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

const pkgPath = path.resolve(__dirname, "..", "package.json");
const manifest = JSON.parse(readFileSync(pkgPath, "utf-8"));

assert.deepEqual(manifest.activationEvents, [
  "onLanguage:python",
  "onCommand:stackemic.showOutput",
  "onView:stackemic.workspaceStatus",
  "onView:stackemic.routes",
]);
assert.equal(manifest.contributes?.commands?.length >= 5, true);
assert.equal(manifest.name, "stackemic");
assert.equal(manifest.publisher, "stackemic");
assert.equal(manifest.private, false);
assert.equal(manifest.repository.url, "https://github.com/LunisticAi/Stackemic.git");
assert.equal(manifest.repository.directory, "packages/apps/vscode");
assert.equal(manifest.main, "./dist/extension.js");
assert.deepEqual(manifest.capabilities.untrustedWorkspaces, {
  supported: "limited",
  description: "Stackemic starts its language servers only after Workspace Trust is granted.",
  restrictedConfigurations: [
    "stackemic.server.bootstrapPython",
    "stackemic.lsp.args",
    "stackemic.metadata.module",
    "stackemic.metadata.importPaths",
    "stackemic.metadata.symbol",
    "stackemic.metadata.timeoutMs",
    "stackemic.metadata.artifactsPath",
    "stackemic.metadata.python",
  ],
});
assert.equal(manifest.engines.vscode, ">=1.116.0");
assert.equal(manifest.files.includes("dist/*.js"), true);
assert.equal(manifest.files.includes("dist"), false);
assert.equal(
  manifest.files.some((entry: string) => entry.startsWith("node_modules/")),
  false,
);
assert.equal(manifest.files.includes("server/wheelhouse"), true);
const trackedWheelhouse = spawnSync("git", ["ls-files", "server/wheelhouse"], {
  cwd: path.resolve(__dirname, ".."),
  encoding: "utf-8",
});
assert.equal(trackedWheelhouse.status, 0);
assert.equal(trackedWheelhouse.stdout.trim(), "");
assert.equal(manifest.files.includes("LICENSE"), true);
assert.equal(manifest.files.includes("src/highlighting.ts"), false);
assert.equal(manifest.files.includes("dist/tests"), false);
assert.equal(manifest.files.includes("dist/stackemic-vscode.vsix"), false);
assert.equal(manifest.files.includes("README.md"), true);
assert.equal(manifest.files.includes("package.json"), true);
assert.equal(manifest.files.includes("media/stackemic.svg"), true);
assert.equal(manifest.files.includes("tests"), false);
assert.equal(manifest.scripts["vscode:prepublish"], "npm run build && npm run bundle:server");
assert.equal(manifest.scripts["bundle:server"], "node scripts/bundle-server.mjs");
assert.equal(manifest.scripts.build.includes("npm run typecheck && esbuild"), true);
assert.equal(
  manifest.scripts["package:vsix"],
  "vsce package --out dist/stackemic-vscode.vsix",
);
assert.equal(manifest.files.includes("tests/fixtures"), false);
assert.equal(manifest.dependencies["vscode-languageclient"], "11.0.0");
assert.equal(manifest.devDependencies["@vscode/vsce"], "4.1.1");
assert.equal(manifest.devDependencies.esbuild, "0.28.2");
assert.equal(manifest.devDependencies["@types/vscode"], "1.116.0");
for (const v of Object.values(manifest.dependencies || {})) {
  assert.equal(String(v).startsWith("^"), false);
  assert.equal(String(v).startsWith("~"), false);
}
for (const v of Object.values(manifest.devDependencies || {})) {
  assert.equal(String(v).startsWith("^"), false);
  assert.equal(String(v).startsWith("~"), false);
}

const fixturePath = path.resolve(__dirname, "fixtures", "bad_stackemic_app.py");
const fixtureContents = readFileSync(fixturePath, "utf-8");
assert.match(fixtureContents, /^from stackemic import .*\bBaseModel\b/m);
const configurations = manifest.contributes.configuration;
assert.equal(Array.isArray(configurations), true);
assert.deepEqual(configurations.map((entry: { title: string }) => entry.title), [
  "Stackemic",
  "Stackemic: Advanced",
]);
const properties = Object.assign(
  {},
  ...configurations.map((entry: { properties: Record<string, unknown> }) => entry.properties),
);
for (const property of Object.values(properties) as Array<{ scope?: string }>) {
  assert.equal(property.scope, "resource");
}
assert.equal(properties["stackemic.pythonPath"], undefined);
assert.equal(properties["stackemic.runtimeResolve.enabled"], undefined);
assert.equal(properties["stackemic.runtimeResolve.module"], undefined);
assert.equal(properties["stackemic.runtimeResolve.pythonPath"], undefined);
assert.equal(properties["stackemic.runtimeResolve.appSymbol"], undefined);
assert.equal(properties["stackemic.runtimeResolve.timeoutMs"], undefined);
assert.equal(properties["stackemic.diagnostics.enableRuntime"], undefined);
assert.equal(properties["stackemic.server.bootstrapPython"].default, "");
assert.equal(properties["stackemic.enabled"].default, "auto");
assert.deepEqual(properties["stackemic.enabled"].enum, ["auto", "on", "off"]);
assert.equal(properties["stackemic.metadata.pythonPath"], undefined);
assert.deepEqual(properties["stackemic.metadata.importPaths"].default, []);
assert.equal(properties["stackemic.metadata.importPaths"].type, "array");
assert.equal(properties["stackemic.metadata.module"].default, "");
assert.equal(properties["stackemic.metadata.symbol"].default, "app");
assert.equal(properties["stackemic.metadata.timeoutMs"].default, 10000);
assert.equal(properties["stackemic.metadata.artifactsPath"].default, "");
assert.equal(properties["stackemic.metadata.python"].default, "");
assert.equal(properties["stackemic.metadata.python"].scope, "resource");
for (const setting of manifest.capabilities.untrustedWorkspaces.restrictedConfigurations) {
  assert.notEqual(properties[setting], undefined, `unknown restricted setting ${setting}`);
}
assert.deepEqual(manifest.contributes.semanticTokenModifiers, [
  {
    id: "stackemic",
    description: "Stackemic framework symbols",
  },
  {
    id: "metadata",
    description: "Symbol matched to generated metadata",
  },
  {
    id: "missingMetadata",
    description: "Symbol without metadata match",
  },
  {
    id: "inactiveRoute",
    description: "Inactive generated route metadata",
  },
  {
    id: "plugin",
    description: "Plugin or stack binding",
  },
  {
    id: "policy",
    description: "Policy metadata marker",
  },
  {
    id: "fieldParam",
    description: "Field-backed endpoint parameter",
  },
  {
    id: "externalParam",
    description: "External endpoint parameter",
  },
  {
    id: "unsupportedOperation",
    description: "Unsupported session or body operation",
  },
  {
    id: "blockedMode",
    description: "Blocked generated method mode",
  },
  {
    id: "explicitOverride",
    description: "Explicit variant override",
  },
  {
    id: "methodState",
    description: "Method-state metadata present",
  },
]);
assert.equal(manifest.contributes.configurationDefaults["editor.semanticHighlighting.enabled"], true);

assert.deepEqual(manifest.contributes.viewsContainers.activitybar, [
  {
    id: "stackemic",
    title: "Stackemic",
    icon: "media/stackemic.svg",
  },
]);
assert.deepEqual(
  manifest.contributes.views.stackemic.map((view: { id: string }) => view.id),
  ["stackemic.workspaceStatus", "stackemic.routes"],
);
assert.equal(manifest.activationEvents.includes("onView:stackemic.workspaceStatus"), true);
assert.equal(manifest.activationEvents.includes("onView:stackemic.routes"), true);
const viewCommands = new Set(
  manifest.contributes.menus["view/item/context"].map((entry: { command: string }) => entry.command),
);
const contributedCommands = new Set(
  manifest.contributes.commands.map((entry: { command: string }) => entry.command),
);
for (const command of [
  "stackemic.showStatus",
  "stackemic.openSource",
  "stackemic.openSettings",
  "stackemic.enableWorkspace",
]) {
  assert.equal(contributedCommands.has(command), true, `missing interface command ${command}`);
}
assert.equal(viewCommands.has("stackemic.openSource"), true);
assert.equal(viewCommands.has("stackemic.explainEndpoint"), true);
assert.equal(
  manifest.contributes.configurationDefaults["editor.semanticTokenColorCustomizations"],
  undefined,
);
