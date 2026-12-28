// Editor-level end-to-end tests for the Stackemic VS Code extension.
//
// Each scenario starts an isolated code-server (own user data and extension folders,
// `--auth none`, a free loopback port), installs the packaged VSIX and the probe
// extension, opens a fixture workspace in headless Chromium, and checks what the
// probe reads through the real VS Code API.
//
// Environment:
//   STACKEMIC_E2E_CODE_SERVER  code-server executable (default: `code-server` on PATH)
//   STACKEMIC_E2E_BROWSER      Chromium executable for Playwright (default: Playwright's own)
//   STACKEMIC_E2E_PYTHON       Python with Stackemic installed, used as each fixture's
//                              `.venv/bin/python` (default: the repository `.venv`)
//   STACKEMIC_E2E_VSIX         VSIX to test (default: dist/stackemic-vscode.vsix)
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { chmodSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const here = path.dirname(fileURLToPath(import.meta.url));
const packageRoot = path.resolve(here, "..");
const repoRoot = path.resolve(packageRoot, "../../..");
const resultsDir = path.join(here, ".results");
const SCENARIO_TIMEOUT_MS = 300_000;

const codeServer = process.env.STACKEMIC_E2E_CODE_SERVER || "code-server";
const browserExecutable = process.env.STACKEMIC_E2E_BROWSER || undefined;
const fixturePython =
  process.env.STACKEMIC_E2E_PYTHON || path.join(repoRoot, ".venv", "bin", "python");
const vsix = path.resolve(process.env.STACKEMIC_E2E_VSIX || path.join(packageRoot, "dist", "stackemic-vscode.vsix"));

// Hints of the valid app, in document order: [text of the line, label, placement].
// "end" is the end of the line; another placement is the text the hint follows.
function graphHints(application) {
  return [
    ["class Item(", "items · /api/items · 2 endpoints", "end"],
    ['__tablename__ = "items"', "+ created_at, updated_at", "end"],
    ["    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)", "PK", "end"],
    ["    name: Mapped[str]", "required", "end"],
    ["    @POST", "/api/items/create", "end"],
    ["def create(", ": EndpointContext", "self"],
    ["def create(", ": str [body]", ", name"],
    ["Session.add(item)", "insert items", "end"],
    ['@GET("everything")', "/api/items/everything", "end"],
    ["def list_all(", ": EndpointContext", "self"],
    ["Session.query(Item)", "select items", "end"],
    ["class Tag(", "tags · used by Tags", "end"],
    ["mapped_column(Integer, primary_key=True)", "PK", "end"],
    ["    label: Mapped[str]", "required", "end"],
    ["class Tags(", "over Tag · tags · /api/tags · 1 endpoint", "end"],
    [null, "/api/tags/popular", "end"],
    ["def popular(", ": EndpointContext", "self"],
    ["Session.query(Tag)", "select tags", "end"],
    ["api = Stackemic(", `${application} · 2 stacks · 3 routes`, "end"],
    ["stacks=[Item, Tags]", "/api/items, /api/tags", "end"],
  ];
}

const GRAPH_HOVERS = [
  ["def create(", "create"],
  ["class Item(", "Item"],
  ["class Tags(", "Tags"],
  ["    name: Mapped[str]", "name"],
  ["api = Stackemic(", "Stackemic"],
];

const scenarios = [
  {
    name: "root-app",
    fixture: "root-app",
    project: ".",
    document: "app.py",
    application: "e2e-shop",
    hovers: GRAPH_HOVERS,
    check: checkGraph,
  },
  {
    name: "nested-app",
    fixture: "nested-app",
    project: "backend",
    document: "backend/app.py",
    application: "e2e-backend",
    hovers: GRAPH_HOVERS,
    check: checkGraph,
  },
  {
    name: "broken-app",
    fixture: "broken-app",
    project: ".",
    document: "app.py",
    application: "e2e-broken",
    hovers: [],
    fixes: [
      "STACKEMIC_ROUTE_PARAM_MISSING",
      "STACKEMIC_ENDPOINT_SELF_REQUIRED",
      "STACKEMIC_DECORATOR_OPTION_UNKNOWN",
    ],
    check: checkBroken,
  },
];

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { encoding: "utf-8", ...options });
  if (result.status !== 0) {
    throw new Error(`${command} ${args.join(" ")} failed:\n${result.stdout}\n${result.stderr}`);
  }
  return result.stdout;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

async function waitFor(check, timeoutMs, description) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await check()) {
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`Timed out waiting for ${description}`);
}

function packageProbe(workDir) {
  const output = path.join(workDir, "stackemic-e2e-probe.vsix");
  run(
    process.execPath,
    [
      path.join(packageRoot, "node_modules", "@vscode", "vsce", "vsce"),
      "package",
      "--allow-missing-repository",
      "--skip-license",
      "--out",
      output,
    ],
    { cwd: path.join(here, "probe") },
  );
  return output;
}

function prepareWorkspace(scenario, workDir) {
  const workspace = path.join(workDir, scenario.fixture);
  cpSync(path.join(here, "fixtures", scenario.fixture), workspace, { recursive: true });
  // The project's `.venv/bin/python` runs the fixture Python with this checkout's
  // Stackemic sources. A symlink would not work: without `pyvenv.cfg` beside it,
  // Python resolves the link and starts the base interpreter.
  const venvBin = path.join(workspace, scenario.project, ".venv", "bin");
  mkdirSync(venvBin, { recursive: true });
  const projectPython = path.join(venvBin, "python");
  const sources = path.join(repoRoot, "packages", "stackemic", "src");
  writeFileSync(
    projectPython,
    `#!/bin/sh\nPYTHONPATH="${sources}\${PYTHONPATH:+:\$PYTHONPATH}" exec "${fixturePython}" "$@"\n`,
  );
  chmodSync(projectPython, 0o755);
  return workspace;
}

function prepareEditor(workDir, probeVsix) {
  const userData = path.join(workDir, "user-data");
  const extensions = path.join(workDir, "extensions");
  mkdirSync(path.join(userData, "User"), { recursive: true });
  writeFileSync(
    path.join(userData, "User", "settings.json"),
    JSON.stringify({
      "workbench.startupEditor": "none",
      "security.workspace.trust.enabled": false,
      "telemetry.telemetryLevel": "off",
      "extensions.autoUpdate": false,
    }),
  );
  for (const extension of [vsix, probeVsix]) {
    run(codeServer, [
      "--user-data-dir",
      userData,
      "--extensions-dir",
      extensions,
      "--install-extension",
      extension,
      "--force",
    ]);
  }
  return { userData, extensions };
}

async function runScenario(scenario, probeVsix) {
  const workDir = mkdtempSync(path.join(tmpdir(), `stackemic-e2e-${scenario.name}-`));
  const workspace = prepareWorkspace(scenario, workDir);
  const { userData, extensions } = prepareEditor(workDir, probeVsix);
  const resultPath = path.join(workDir, "probe-result.json");
  const port = await freePort();
  const serverLog = [];
  const server = spawn(
    codeServer,
    [
      "--auth",
      "none",
      "--bind-addr",
      `127.0.0.1:${port}`,
      "--disable-telemetry",
      "--disable-update-check",
      "--disable-workspace-trust",
      "--user-data-dir",
      userData,
      "--extensions-dir",
      extensions,
    ],
    {
      detached: true,
      env: {
        ...process.env,
        STACKEMIC_E2E_RESULT: resultPath,
        STACKEMIC_E2E_DOCUMENT: path.join(workspace, scenario.document),
        STACKEMIC_E2E_HOVERS: JSON.stringify(scenario.hovers),
        STACKEMIC_E2E_FIX_CODES: (scenario.fixes ?? []).join(","),
      },
    },
  );
  server.stdout.on("data", (chunk) => serverLog.push(String(chunk)));
  server.stderr.on("data", (chunk) => serverLog.push(String(chunk)));
  let browser;
  try {
    await waitFor(
      async () => {
        try {
          return (await fetch(`http://127.0.0.1:${port}/healthz`)).ok;
        } catch {
          return false;
        }
      },
      60_000,
      "code-server to listen",
    );
    browser = await chromium.launch({ headless: true, executablePath: browserExecutable });
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
    await page.goto(`http://127.0.0.1:${port}/?folder=${encodeURIComponent(workspace)}`);
    await waitFor(() => existsSync(resultPath), SCENARIO_TIMEOUT_MS, `the probe result of ${scenario.name}`);
    await page.waitForTimeout(1500);
    mkdirSync(resultsDir, { recursive: true });
    await page.screenshot({ path: path.join(resultsDir, `${scenario.name}.png`) });
    const result = JSON.parse(readFileSync(resultPath, "utf-8"));
    result.statusBar = await page.locator(".statusbar").innerText();
    result.source = readFileSync(path.join(workspace, scenario.document), "utf-8");
    writeFileSync(path.join(resultsDir, `${scenario.name}.json`), JSON.stringify(result, null, 2));
    return result;
  } catch (error) {
    error.message += `\ncode-server output:\n${serverLog.join("").slice(-4000)}`;
    throw error;
  } finally {
    await browser?.close();
    try {
      process.kill(-server.pid, "SIGTERM");
    } catch {
      // The server already exited.
    }
    rmSync(workDir, { recursive: true, force: true });
  }
}

function expectedPosition(lines, lineText, placement, index) {
  const line =
    lineText === null
      ? lines.findIndex((text, at) => text === "    @GET" && at > lines.findIndex((t) => t.startsWith("class Tags(")))
      : lines.findIndex((text) => text.includes(lineText));
  assert.ok(line >= 0, `fixture line not found: ${lineText}`);
  const text = lines[line];
  if (placement === "end") {
    return [line, text.length];
  }
  const start = text.indexOf(placement);
  assert.ok(start >= 0, `placement ${placement} not found in ${text} (${index})`);
  return [line, start + placement.length];
}

function checkCommon(result) {
  assert.equal(result.error, undefined, result.error);
  assert.equal(result.stackemicActive, true, "the Stackemic extension is not active");
  const labels = result.inlayHints.map((hint) => hint.label).join(" | ");
  assert.equal(labels.includes("unresolved"), false, labels);
  assert.equal(/stack_[0-9a-f]{6,}/.test(labels), false, `raw route ids in hints: ${labels}`);
}

function checkGraph(scenario, result) {
  checkCommon(result);
  const lines = result.source.split("\n");

  const tokens = new Map(result.semanticTokens.map((token) => [token.text, token.type]));
  for (const [text, type] of [["Item", "class"], ["create", "function"], ["Session", "variable"], ["POST", "function"]]) {
    assert.equal(tokens.get(text), type, `semantic token for ${text}`);
  }
  assert.ok(result.semanticTokens.every((token) => /^[\w"/{}.-]+$/.test(token.text)), "a token covers more than a name");

  const actual = result.inlayHints.map((hint) => [hint.line, hint.character, hint.label]);
  const expected = graphHints(scenario.application).map(([lineText, label, placement], index) => [
    ...expectedPosition(lines, lineText, placement, index),
    label,
  ]);
  const order = (left, right) => left[0] - right[0] || left[1] - right[1];
  assert.deepEqual([...actual].sort(order), [...expected].sort(order));

  const hovers = result.hovers;
  assert.ok(hovers["def create(|create"].startsWith("### `POST /api/items/create`"), hovers["def create(|create"]);
  assert.ok(hovers["def create(|create"].includes("- `name` (body, `str`, required)"));
  assert.ok(hovers["class Item(|Item"].startsWith("### Stack `Item`"));
  assert.ok(hovers["class Item(|Item"].includes("Table `items` · route base `/api/items`"));
  assert.ok(hovers["class Tags(|Tags"].includes("Stack over `Tag` (table `tags`)"));
  assert.ok(hovers["    name: Mapped[str]|name"].startsWith("### Field `Item.name`"));
  assert.ok(hovers["api = Stackemic(|Stackemic"].startsWith(`### App \`${scenario.application}\``));

  assert.deepEqual(result.diagnostics.filter((item) => item.severity === 0), [], "a valid app shows errors");
  assert.ok(!result.statusBar.includes("graph not loaded"), result.statusBar);
}

function checkBroken(scenario, result) {
  checkCommon(result);
  const byCode = (code) => result.diagnostics.filter((item) => item.code === code);

  const [parameter] = byCode("STACKEMIC_ROUTE_PARAM_MISSING");
  assert.equal(parameter?.severity, 0);
  assert.equal(parameter.text, "{mascot_id}");
  assert.equal(parameter.message, "The path has {mascot_id}, but frames() has no mascot_id parameter.");
  assert.ok(parameter.docs.endsWith("14-editor-diagnostics.md#stackemic_route_param_missing"), parameter.docs);

  const [self] = byCode("STACKEMIC_ENDPOINT_SELF_REQUIRED");
  assert.equal(self?.text, "create");

  const [option] = byCode("STACKEMIC_DECORATOR_OPTION_UNKNOWN");
  assert.equal(option?.text, "route");
  assert.ok(option.message.startsWith('GET has no option `route`. Pass the path first: @GET("everything").'));

  const graph = byCode("STACKEMIC_METADATA_IMPORT_FAILED");
  assert.deepEqual(graph.map((item) => item.text).sort(), ["Stackemic", "import payments"]);
  assert.ok(graph.every((item) => item.severity === 1), "a discovered app that does not load is a warning");
  assert.ok(graph[0].message.includes("ModuleNotFoundError: No module named 'payments'"), graph[0].message);
  assert.ok(result.statusBar.includes("Stackemic: graph not loaded"), result.statusBar);

  assert.deepEqual(
    result.fixes.map((fix) => [fix.code, fix.title, fix.applied, fix.removed]),
    [
      ["STACKEMIC_ROUTE_PARAM_MISSING", "Add parameter `mascot_id: str`", true, true],
      ["STACKEMIC_ENDPOINT_SELF_REQUIRED", "Add `self`", true, true],
      ["STACKEMIC_DECORATOR_OPTION_UNKNOWN", 'Change to `@GET("everything")`', true, true],
    ],
  );
  assert.ok(result.textAfterFixes.includes("def frames(self, mascot_id: str) -> list[BaseModel]:"));
  assert.ok(result.textAfterFixes.includes("def create(self, name) -> BaseModel:"));
  assert.ok(result.textAfterFixes.includes('    @GET("everything")\n'));
  assert.deepEqual(
    [...new Set(result.diagnosticsAfterFixes.filter((item) => item.severity === 0).map((item) => item.code))],
    [],
    "source errors remain after the quick fixes",
  );
}

function checkScenario(scenario, result) {
  scenario.check(scenario, result);
}

async function main() {
  assert.ok(existsSync(vsix), `VSIX not found: ${vsix}; run npm run package:vsix first`);
  assert.ok(existsSync(fixturePython), `fixture Python not found: ${fixturePython}`);
  const selected = process.argv.slice(2);
  const workDir = mkdtempSync(path.join(tmpdir(), "stackemic-e2e-probe-"));
  const probeVsix = packageProbe(workDir);
  const failures = [];
  try {
    for (const scenario of scenarios) {
      if (selected.length && !selected.includes(scenario.name)) {
        continue;
      }
      const started = Date.now();
      try {
        const result = await runScenario(scenario, probeVsix);
        checkScenario(scenario, result);
        console.log(`ok ${scenario.name} (${Date.now() - started} ms)`);
      } catch (error) {
        failures.push(scenario.name);
        console.log(`not ok ${scenario.name} (${Date.now() - started} ms)\n${error.message}`);
      }
    }
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
  console.log(`results: ${resultsDir}`);
  if (failures.length) {
    process.exitCode = 1;
  }
}

await main();
