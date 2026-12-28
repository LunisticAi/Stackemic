import { existsSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const packageDir = path.resolve(scriptDir, "..");
const repoRoot = path.resolve(packageDir, "../../..");
const wheelhouse = path.join(packageDir, "server", "wheelhouse");
const manifestName = "wheelhouse-manifest.json";
const candidateOverride = process.env.STACKEMIC_VSCODE_WHEEL_DIR;
const generatedCandidates = path.join(packageDir, "server", ".wheel-candidates");
const packageManifest = JSON.parse(readFileSync(path.join(packageDir, "package.json"), "utf-8"));
const wheelhouseBuilder = path.join(repoRoot, "tools", "build_vscode_wheelhouse.py");

function packagePath(relativePath) {
  const resolved = path.resolve(packageDir, relativePath);
  const pyproject = path.join(resolved, "pyproject.toml");
  if (!existsSync(pyproject)) {
    throw new Error(`Cannot bundle missing Python package: ${resolved}`);
  }
  return resolved;
}

// The launcher installs `stackemic-lsp` only. These are that package and its
// dependencies from this workspace.
const localPackages = [
  packagePath("../../tooling/language-server"),
  packagePath("../../stackemic"),
];

if (process.argv.includes("--print-local-packages")) {
  process.stdout.write(`${JSON.stringify(localPackages, null, 2)}\n`);
  process.exit(0);
}

function usablePython(command) {
  const version = spawnSync(
    command,
    ["-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
    { encoding: "utf-8" },
  );
  if (version.status !== 0) {
    return false;
  }
  const pip = spawnSync(command, ["-m", "pip", "--version"], { encoding: "utf-8" });
  return pip.status === 0;
}

function resolvePython() {
  // The interpreter selects the Python version of the wheels, so a set PYTHON has no fallback.
  const selected = process.env.PYTHON;
  if (selected) {
    if (!usablePython(selected)) {
      throw new Error(`PYTHON is ${selected}, which is not Python >=3.11 with pip.`);
    }
    return selected;
  }
  const candidates = [
    "python3.11",
    "python3.12",
    "python3.13",
    "python3.14",
    "python3",
    "python",
  ];
  for (const candidate of candidates) {
    if (usablePython(candidate)) {
      return candidate;
    }
  }
  throw new Error("No Python >=3.11 with pip found. Set PYTHON to a valid interpreter.");
}

const python = resolvePython();
let candidateDir = candidateOverride ? path.resolve(candidateOverride) : generatedCandidates;
if (!candidateOverride) {
  rmSync(candidateDir, { recursive: true, force: true });
  mkdirSync(candidateDir, { recursive: true });
  const candidates = spawnSync(
    python,
    ["-m", "pip", "wheel", "--no-deps", "--wheel-dir", candidateDir, ...localPackages],
    { cwd: repoRoot, encoding: "utf-8", stdio: "inherit" },
  );
  if (candidates.status !== 0) {
    process.exit(candidates.status ?? 1);
  }
}
if (!existsSync(candidateDir)) {
  throw new Error(`Candidate release wheel directory is missing: ${candidateDir}`);
}

rmSync(wheelhouse, { recursive: true, force: true });
mkdirSync(wheelhouse, { recursive: true });
const result = spawnSync(
  python,
  [
    wheelhouseBuilder,
    "--candidate-dir",
    candidateDir,
    "--wheelhouse",
    wheelhouse,
    "--extension-version",
    packageManifest.version,
  ],
  { cwd: repoRoot, encoding: "utf-8", stdio: "inherit" },
);

if (!existsSync(path.join(wheelhouse, manifestName))) {
  throw new Error(`Generated wheelhouse manifest is missing: ${manifestName}`);
}

if (!candidateOverride) {
  rmSync(candidateDir, { recursive: true, force: true });
}

if (result.status !== 0) {
  process.exit(result.status ?? 1);
}
