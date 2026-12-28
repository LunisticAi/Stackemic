import { spawnSync, spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import {
  existsSync,
  linkSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import process from "node:process";

type LauncherOptions = {
  extensionDir: string;
  storageDir: string;
  bootstrapPython: string;
  /** Only create or reuse the server environment, then print its Python as JSON. */
  prepare: boolean;
  lspArgs: string[];
};

const SERVER_PACKAGE_NAME = "stackemic-lsp";
const INSTALL_MARKER = ".stackemic-lsp-install.json";
const WHEELHOUSE_MANIFEST = "wheelhouse-manifest.json";
const INSTALL_LOCK_TIMEOUT_MS = 120_000;
const INSTALLER_PACKAGE_NAME = "pip";

type WheelhouseManifest = {
  extension_version: string;
  format_version: number;
  packages: Record<string, string>;
  target: { architecture: string; os: string; python: string };
  wheels: Array<{ filename: string; name: string; sha256: string; size: number; version: string }>;
};

export function parseArgs(argv: string[]): LauncherOptions {
  const separator = argv.indexOf("--");
  const ownArgs = separator >= 0 ? argv.slice(0, separator) : argv;
  const lspArgs = separator >= 0 ? argv.slice(separator + 1) : [];
  let extensionDir = "";
  let storageDir = "";
  let bootstrapPython = "";
  let prepare = false;

  for (let index = 0; index < ownArgs.length; index += 1) {
    const current = ownArgs[index];
    const next = ownArgs[index + 1] || "";
    if (current === "--extension-dir") {
      extensionDir = next;
      index += 1;
    } else if (current === "--storage-dir") {
      storageDir = next;
      index += 1;
    } else if (current === "--bootstrap-python") {
      bootstrapPython = next;
      index += 1;
    } else if (current === "--prepare") {
      prepare = true;
    }
  }

  if (!extensionDir) {
    throw new Error("Stackemic LSP launcher requires --extension-dir");
  }
  if (!storageDir) {
    throw new Error("Stackemic LSP launcher requires --storage-dir");
  }

  return {
    extensionDir,
    storageDir,
    bootstrapPython:
      bootstrapPython ||
      process.env.STACKEMIC_SERVER_BOOTSTRAP_PYTHON ||
      resolveBootstrapPython(extensionDir),
    prepare,
    lspArgs,
  };
}

/** True when `command` is Python 3.11+ that can create a venv; ensurepip is not required. */
export function canCreateServerVenv(command: string): boolean {
  const version = spawnSync(
    command,
    ["-c", "import sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
    { encoding: "utf-8" },
  );
  if (version.status !== 0) {
    return false;
  }
  const probe = mkdtempSync(path.join(tmpdir(), "stackemic-server-venv-"));
  try {
    const created = spawnSync(command, ["-m", "venv", "--without-pip", probe], {
      encoding: "utf-8",
    });
    if (created.status !== 0) {
      return false;
    }
    const checked = spawnSync(venvPython(probe), ["-c", "import encodings"], { encoding: "utf-8" });
    return checked.status === 0;
  } finally {
    rmSync(probe, { recursive: true, force: true });
  }
}

function resolveBootstrapPython(extensionDir: string): string {
  const manifestPath = path.join(extensionDir, "server", "wheelhouse", WHEELHOUSE_MANIFEST);
  if (!existsSync(manifestPath)) {
    throw new Error(`Bundled Stackemic LSP wheelhouse manifest is missing: ${manifestPath}`);
  }
  const targetPython = (JSON.parse(readFileSync(manifestPath, "utf-8")) as WheelhouseManifest).target.python;
  if (!/^3\.(10|11|12|13|14)$/.test(targetPython)) {
    throw new Error(`Bundled Stackemic LSP has unsupported Python target: ${targetPython}`);
  }
  for (const candidate of [`python${targetPython}`, "python3", "python"]) {
    if (canCreateServerVenv(candidate) && bootstrapPythonVersion(candidate) === targetPython) {
      return candidate;
    }
  }
  throw new Error(
    `This Stackemic VSIX requires Python ${targetPython} with venv support. Install the matching VSIX variant or configure stackemic.server.bootstrapPython.`,
  );
}

function venvPython(venvDir: string): string {
  return process.platform === "win32"
    ? path.join(venvDir, "Scripts", "python.exe")
    : path.join(venvDir, "bin", "python");
}

function wheelhousePath(extensionDir: string): string {
  return path.join(extensionDir, "server", "wheelhouse");
}

function bootstrapPythonVersion(command: string): string {
  const result = spawnSync(command, ["-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"], {
    encoding: "utf-8",
  });
  if (result.status !== 0) {
    throw new Error(`Could not inspect Stackemic bootstrap Python: ${result.stderr}`);
  }
  return result.stdout.trim();
}

function wheelhouseFingerprint(manifestSource: string): string {
  return createHash("sha256").update(manifestSource).digest("hex");
}

/** Returns the file name of the pip wheel that installs the server into its environment. */
export function installerWheel(manifest: WheelhouseManifest): string {
  const installers = manifest.wheels.filter((wheel) => wheel.name === INSTALLER_PACKAGE_NAME);
  if (installers.length === 0) {
    throw new Error("Bundled Stackemic LSP wheelhouse has no pip wheel");
  }
  if (installers.length > 1) {
    throw new Error("Bundled Stackemic LSP wheelhouse has more than one pip wheel");
  }
  return installers[0].filename;
}

/**
 * The environment is created without pip, so a bootstrap Python without
 * ensurepip works; pip runs from its bundled wheel inside the new environment.
 */
export function serverEnvironmentCommands(paths: {
  bootstrapPython: string;
  destination: string;
  environmentPython: string;
  installer: string;
  wheelhouse: string;
  packageSpec: string;
}): { create: [string, string[]]; install: [string, string[]] } {
  return {
    create: [paths.bootstrapPython, ["-m", "venv", "--without-pip", paths.destination]],
    install: [
      paths.environmentPython,
      [
        path.join(paths.installer, "pip"),
        "install",
        "--disable-pip-version-check",
        "--no-index",
        "--find-links",
        paths.wheelhouse,
        paths.packageSpec,
      ],
    ],
  };
}

function assertWheelhouse(extensionDir: string, bootstrapPython: string): {
  fingerprint: string;
  installer: string;
  manifest: WheelhouseManifest;
  path: string;
} {
  const wheelhouse = wheelhousePath(extensionDir);
  if (!existsSync(wheelhouse)) {
    throw new Error(`Bundled Stackemic LSP wheelhouse is missing: ${wheelhouse}`);
  }
  const manifestPath = path.join(wheelhouse, WHEELHOUSE_MANIFEST);
  if (!existsSync(manifestPath)) {
    throw new Error(`Bundled Stackemic LSP wheelhouse manifest is missing: ${manifestPath}`);
  }
  const manifestSource = readFileSync(manifestPath, "utf-8");
  const manifest = JSON.parse(manifestSource) as WheelhouseManifest;
  const expectedTarget = {
    architecture: process.arch,
    os: process.platform,
    python: bootstrapPythonVersion(bootstrapPython),
  };
  if (
    manifest.format_version !== 1 ||
    manifest.target.architecture !== expectedTarget.architecture ||
    manifest.target.os !== expectedTarget.os ||
    manifest.target.python !== expectedTarget.python
  ) {
    throw new Error(
      `Bundled Stackemic LSP target ${JSON.stringify(manifest.target)} does not match ${JSON.stringify(expectedTarget)}`,
    );
  }
  const actualWheels = readdirSync(wheelhouse).filter((name) => name.endsWith(".whl")).sort();
  const declaredWheels = manifest.wheels.map((wheel) => wheel.filename).sort();
  if (JSON.stringify(actualWheels) !== JSON.stringify(declaredWheels)) {
    throw new Error("Bundled Stackemic LSP wheelhouse does not match its manifest");
  }
  for (const wheel of manifest.wheels) {
    const payload = readFileSync(path.join(wheelhouse, wheel.filename));
    const digest = createHash("sha256").update(payload).digest("hex");
    if (payload.byteLength !== wheel.size || digest !== wheel.sha256) {
      throw new Error(`Bundled Stackemic LSP wheel failed verification: ${wheel.filename}`);
    }
  }
  if (manifest.packages[SERVER_PACKAGE_NAME] !== manifest.extension_version) {
    throw new Error("Bundled Stackemic LSP version does not match the extension version");
  }
  return {
    fingerprint: wheelhouseFingerprint(manifestSource),
    installer: path.join(wheelhouse, installerWheel(manifest)),
    manifest,
    path: wheelhouse,
  };
}

function runChecked(command: string, args: string[], description: string): void {
  const result = spawnSync(command, args, { encoding: "utf-8" });
  if (result.status !== 0) {
    const details = [result.error?.message, result.stdout, result.stderr].filter(Boolean).join("\n");
    throw new Error(`${description} failed with exit code ${result.status ?? "unknown"}\n${details}`);
  }
}

function readInstallMarker(venvDir: string): { package: string; fingerprint: string } | null {
  const markerPath = path.join(venvDir, INSTALL_MARKER);
  if (!existsSync(markerPath)) {
    return null;
  }
  try {
    return JSON.parse(readFileSync(markerPath, "utf-8"));
  } catch {
    return null;
  }
}

function writeInstallMarker(venvDir: string, packageSpec: string, fingerprint: string): void {
  writeFileSync(
    path.join(venvDir, INSTALL_MARKER),
    JSON.stringify({ package: packageSpec, fingerprint }, null, 2),
  );
}

function hasCurrentServerInstall(venvDir: string, packageSpec: string, fingerprint: string): boolean {
  const marker = readInstallMarker(venvDir);
  return marker?.package === packageSpec && marker.fingerprint === fingerprint;
}

function installedServerVersion(python: string): string | null {
  const result = spawnSync(
    python,
    ["-c", `import importlib.metadata; print(importlib.metadata.version('${SERVER_PACKAGE_NAME}'))`],
    { encoding: "utf-8" },
  );
  return result.status === 0 ? result.stdout.trim() : null;
}

export function serverEnvironmentName(manifest: WheelhouseManifest, fingerprint: string): string {
  const target = manifest.target;
  return `server-venv-${target.os}-${target.architecture}-py${target.python}-${fingerprint.slice(0, 16)}`;
}

function lockOwnerIsAlive(lockPath: string): boolean {
  try {
    const owner = JSON.parse(readFileSync(lockPath, "utf-8")) as { pid?: unknown };
    if (!Number.isInteger(owner.pid) || Number(owner.pid) <= 0) {
      return false;
    }
    process.kill(Number(owner.pid), 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

function acquireInstallLock(lockPath: string): void {
  const deadline = Date.now() + INSTALL_LOCK_TIMEOUT_MS;
  while (true) {
    const ownerPath = `${lockPath}.${process.pid}.${randomUUID()}`;
    try {
      writeFileSync(ownerPath, JSON.stringify({ pid: process.pid, createdAt: new Date().toISOString() }), {
        flag: "wx",
      });
      linkSync(ownerPath, lockPath);
      unlinkSync(ownerPath);
      return;
    } catch (error) {
      try {
        unlinkSync(ownerPath);
      } catch (unlinkOwnerError) {
        if ((unlinkOwnerError as NodeJS.ErrnoException).code !== "ENOENT") {
          throw unlinkOwnerError;
        }
      }
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") {
        throw error;
      }
      if (!lockOwnerIsAlive(lockPath)) {
        try {
          unlinkSync(lockPath);
        } catch (unlinkError) {
          if ((unlinkError as NodeJS.ErrnoException).code !== "ENOENT") {
            throw unlinkError;
          }
        }
        continue;
      }
      if (Date.now() >= deadline) {
        throw new Error(`Timed out waiting for Stackemic server environment lock: ${lockPath}`);
      }
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 100);
    }
  }
}

function releaseInstallLock(lockPath: string): void {
  try {
    unlinkSync(lockPath);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") {
      throw error;
    }
  }
}

function environmentIsCurrent(
  venvDir: string,
  packageSpec: string,
  packageVersion: string,
  fingerprint: string,
  targetPython: string,
): boolean {
  const python = venvPython(venvDir);
  if (!existsSync(python) || !hasCurrentServerInstall(venvDir, packageSpec, fingerprint)) {
    return false;
  }
  try {
    return bootstrapPythonVersion(python) === targetPython && installedServerVersion(python) === packageVersion;
  } catch {
    return false;
  }
}

function buildServerEnvironment(
  options: LauncherOptions,
  destination: string,
  packageSpec: string,
  packageVersion: string,
  fingerprint: string,
  wheelhouse: { installer: string; path: string },
  targetPython: string,
): void {
  const python = venvPython(destination);
  const commands = serverEnvironmentCommands({
    bootstrapPython: options.bootstrapPython,
    destination,
    environmentPython: python,
    installer: wheelhouse.installer,
    wheelhouse: wheelhouse.path,
    packageSpec,
  });
  runChecked(...commands.create, "Stackemic server venv creation");
  if (bootstrapPythonVersion(python) !== targetPython) {
    throw new Error(`Created Stackemic server environment does not use Python ${targetPython}`);
  }
  runChecked(...commands.install, "Bundled Stackemic LSP installation");
  if (installedServerVersion(python) !== packageVersion) {
    throw new Error(`Created Stackemic server environment does not contain ${packageSpec}`);
  }
  writeInstallMarker(destination, packageSpec, fingerprint);
}

export function ensureServerVenv(options: LauncherOptions): string {
  const wheelhouse = assertWheelhouse(options.extensionDir, options.bootstrapPython);
  const serverVersion = wheelhouse.manifest.packages[SERVER_PACKAGE_NAME];
  const serverPackage = `${SERVER_PACKAGE_NAME}==${serverVersion}`;
  mkdirSync(options.storageDir, { recursive: true });
  const environmentName = serverEnvironmentName(wheelhouse.manifest, wheelhouse.fingerprint);
  const venvDir = path.join(options.storageDir, environmentName);
  const lockPath = path.join(options.storageDir, `${environmentName}.lock`);
  acquireInstallLock(lockPath);
  try {
    if (
      environmentIsCurrent(
        venvDir,
        serverPackage,
        serverVersion,
        wheelhouse.fingerprint,
        wheelhouse.manifest.target.python,
      )
    ) {
      return venvPython(venvDir);
    }
    const temporary = mkdtempSync(path.join(options.storageDir, `${environmentName}.tmp-`));
    const displaced = `${venvDir}.replaced-${process.pid}`;
    try {
      buildServerEnvironment(
        options,
        temporary,
        serverPackage,
        serverVersion,
        wheelhouse.fingerprint,
        wheelhouse,
        wheelhouse.manifest.target.python,
      );
      if (existsSync(venvDir)) {
        rmSync(displaced, { recursive: true, force: true });
        renameSync(venvDir, displaced);
      }
      try {
        renameSync(temporary, venvDir);
      } catch (error) {
        if (existsSync(displaced) && !existsSync(venvDir)) {
          renameSync(displaced, venvDir);
        }
        throw error;
      }
      rmSync(displaced, { recursive: true, force: true });
    } finally {
      rmSync(temporary, { recursive: true, force: true });
    }
    return venvPython(venvDir);
  } finally {
    releaseInstallLock(lockPath);
  }
}

export function main(): void {
  const options = parseArgs(process.argv.slice(2));
  const python = ensureServerVenv(options);
  if (options.prepare) {
    process.stdout.write(`${JSON.stringify({ python })}\n`);
    return;
  }
  const server = spawn(python, ["-m", "stackemic_lsp", ...options.lspArgs], {
    stdio: "inherit",
  });
  let completed = false;
  server.once("error", (error) => {
    if (completed) {
      return;
    }
    completed = true;
    process.stderr.write(`Stackemic language server process failed: ${error.message}\n`);
    process.exit(1);
  });
  server.once("exit", (code, signal) => {
    if (completed) {
      return;
    }
    completed = true;
    if (signal) {
      process.kill(process.pid, signal);
      return;
    }
    process.exit(code ?? 0);
  });
}

if (require.main === module) {
  try {
    main();
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    process.stderr.write(`${message}\n`);
    process.exit(1);
  }
}
