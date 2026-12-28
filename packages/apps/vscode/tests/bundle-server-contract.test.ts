import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const packageRoot = path.resolve(__dirname, "..");
const repoRoot = path.resolve(packageRoot, "../../..");
const script = path.join(packageRoot, "scripts", "bundle-server.mjs");
const wheelhouseBuilder = path.join(repoRoot, "tools", "build_vscode_wheelhouse.py");

function canonicalName(value: string): string {
  return value.replace(/[-_.]+/g, "-").toLowerCase();
}

function projectTable(packagePath: string): string {
  const pyproject = readFileSync(path.join(packagePath, "pyproject.toml"), "utf-8");
  const table = pyproject.match(/^\[project\]\n([\s\S]*?)(?=^\[|(?![\s\S]))/m);
  assert.ok(table, `missing [project] table for ${packagePath}`);
  return table[1];
}

function distributionName(packagePath: string): string {
  const name = projectTable(packagePath).match(/^name\s*=\s*"([^"]+)"/m);
  assert.ok(name, `missing project name for ${packagePath}`);
  return canonicalName(name[1]);
}

function workspaceDependencies(packagePath: string): string[] {
  const dependencies = projectTable(packagePath).match(/^dependencies\s*=\s*\[([\s\S]*?)\]/m);
  if (!dependencies) {
    return [];
  }
  return [...dependencies[1].matchAll(/"([A-Za-z0-9_.-]+)/g)]
    .map((match) => canonicalName(match[1]))
    .filter((name) => name === "stackemic" || name.startsWith("stackemic-"));
}

function builderRequiredPackages(): string[] {
  const source = readFileSync(wheelhouseBuilder, "utf-8");
  const block = source.match(/REQUIRED_PACKAGES = frozenset\(\s*\{([\s\S]*?)\}/);
  assert.ok(block, "missing REQUIRED_PACKAGES in build_vscode_wheelhouse.py");
  return [...block[1].matchAll(/"([^"]+)"/g)].map((match) => canonicalName(match[1]));
}

const result = spawnSync(process.execPath, [script, "--print-local-packages"], {
  cwd: packageRoot,
  encoding: "utf-8",
});

assert.equal(result.status, 0, result.stderr);

const packagePaths = JSON.parse(result.stdout) as string[];

for (const packagePath of packagePaths) {
  assert.equal(
    existsSync(path.join(packagePath, "pyproject.toml")),
    true,
    `missing pyproject.toml for ${packagePath}`,
  );
}

const relativePaths = packagePaths.map((entry) => path.relative(repoRoot, entry));

// The launcher installs `stackemic-lsp` only, so the VSIX bundles that package and its
// workspace dependencies. A larger bundle also needs every release dependency of the
// `stackemic` distribution, and those are not all on PyPI when the VSIX is built.
assert.deepEqual(
  [...relativePaths].sort(),
  [path.join("packages", "tooling", "language-server"), path.join("packages", "stackemic")].sort(),
);
assert.equal(new Set(relativePaths).size, relativePaths.length);

const localDistributions = new Set(packagePaths.map(distributionName));
assert.deepEqual(builderRequiredPackages().sort(), [...localDistributions].sort());
for (const required of builderRequiredPackages()) {
  assert.equal(
    localDistributions.has(required),
    true,
    `wheelhouse builder requires ${required} but bundle-server.mjs has no local source for it`,
  );
}
for (const packagePath of packagePaths) {
  for (const dependency of workspaceDependencies(packagePath)) {
    assert.equal(
      localDistributions.has(dependency),
      true,
      `${distributionName(packagePath)} depends on ${dependency} but bundle-server.mjs has no local source for it`,
    );
  }
}

const source = readFileSync(script, "utf-8");
assert.equal(source.includes("STACKEMIC_VSCODE_WHEEL_DIR"), true);
assert.equal(source.includes('"--no-deps"'), true);
assert.equal(source.includes("build_vscode_wheelhouse.py"), true);
assert.equal(source.includes("wheelhouse-manifest.json"), true);

// A set `PYTHON` selects the Python version of the extension. The script never uses another one.
const unusable = spawnSync(process.execPath, [script], {
  cwd: packageRoot,
  encoding: "utf-8",
  env: { ...process.env, PYTHON: path.join(packageRoot, "no-such-python"), STACKEMIC_VSCODE_WHEEL_DIR: packageRoot },
});
assert.notEqual(unusable.status, 0);
assert.match(unusable.stderr, /PYTHON is .*no-such-python, which is not Python >=3\.11 with pip/);
