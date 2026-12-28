import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  canCreateServerVenv,
  installerWheel,
  parseArgs,
  serverEnvironmentCommands,
  serverEnvironmentName,
} from "../src/serverLauncher";
import { prepareServerEnvironment, ServerSetupError } from "../src/serverPrepare";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const launcherSource = path.resolve(__dirname, "..", "src", "serverLauncher.ts");
const launcherCommand = [process.execPath, "--import", "tsx", launcherSource] as const;

const manifest = {
  extension_version: "1.2.3",
  format_version: 1,
  packages: { pip: "26.3", "stackemic-lsp": "1.2.3" },
  target: { architecture: "arm64", os: "darwin", python: "3.14" },
  wheels: [
    { filename: "pip-26.3-py3-none-any.whl", name: "pip", sha256: "a", size: 1, version: "26.3" },
    {
      filename: "stackemic_lsp-1.2.3-py3-none-any.whl",
      name: "stackemic-lsp",
      sha256: "b",
      size: 1,
      version: "1.2.3",
    },
  ],
};

function hostPython(): string {
  for (const candidate of ["python3", "python"]) {
    const probe = spawnSync(candidate, ["-c", "import sys; raise SystemExit(sys.version_info < (3, 11))"]);
    if (probe.status === 0) {
      return candidate;
    }
  }
  throw new Error("The launcher tests need Python 3.11 or newer on PATH");
}

function temporaryDirectory(prefix: string): string {
  return mkdtempSync(path.join(tmpdir(), prefix));
}

test("server environments are qualified by complete target and wheelhouse fingerprint", () => {
  assert.equal(
    serverEnvironmentName(manifest, "0123456789abcdef0123456789abcdef"),
    "server-venv-darwin-arm64-py3.14-0123456789abcdef",
  );
  assert.notEqual(
    serverEnvironmentName(manifest, "fedcba98765432100123456789abcdef"),
    serverEnvironmentName(manifest, "0123456789abcdef0123456789abcdef"),
  );
});

test("launcher arguments keep extension options separate from LSP arguments", () => {
  assert.deepEqual(
    parseArgs([
      "--extension-dir",
      "/extension",
      "--storage-dir",
      "/storage",
      "--bootstrap-python",
      "/python",
      "--",
      "--stdio",
      "--project-root",
      "/workspace",
    ]),
    {
      extensionDir: "/extension",
      storageDir: "/storage",
      bootstrapPython: "/python",
      prepare: false,
      lspArgs: ["--stdio", "--project-root", "/workspace"],
    },
  );
});

test("launcher prepare mode is a launcher option, not an LSP argument", () => {
  const options = parseArgs([
    "--prepare",
    "--extension-dir",
    "/extension",
    "--storage-dir",
    "/storage",
    "--bootstrap-python",
    "/python",
    "--",
    "--prepare",
  ]);
  assert.equal(options.prepare, true);
  assert.deepEqual(options.lspArgs, ["--prepare"]);
});

test("launcher rejects missing extension and storage directories", () => {
  assert.throws(() => parseArgs(["--storage-dir", "/storage"]), /requires --extension-dir/);
  assert.throws(() => parseArgs(["--extension-dir", "/extension"]), /requires --storage-dir/);
});

test("the server installer is the pip wheel bundled in the wheelhouse", () => {
  assert.equal(installerWheel(manifest), "pip-26.3-py3-none-any.whl");
  assert.throws(
    () => installerWheel({ ...manifest, wheels: manifest.wheels.slice(1) }),
    /has no pip wheel/,
  );
  assert.throws(
    () => installerWheel({ ...manifest, wheels: [...manifest.wheels, manifest.wheels[0]] }),
    /more than one pip wheel/,
  );
});

test("server environments are created without ensurepip and installed with the bundled pip", () => {
  const commands = serverEnvironmentCommands({
    bootstrapPython: "/usr/bin/python3",
    destination: "/storage/venv",
    environmentPython: "/storage/venv/bin/python",
    installer: "/extension/server/wheelhouse/pip-26.3-py3-none-any.whl",
    wheelhouse: "/extension/server/wheelhouse",
    packageSpec: "stackemic-lsp==1.2.3",
  });
  assert.deepEqual(commands.create, [
    "/usr/bin/python3",
    ["-m", "venv", "--without-pip", "/storage/venv"],
  ]);
  assert.deepEqual(commands.install, [
    "/storage/venv/bin/python",
    [
      path.join("/extension/server/wheelhouse/pip-26.3-py3-none-any.whl", "pip"),
      "install",
      "--disable-pip-version-check",
      "--no-index",
      "--find-links",
      "/extension/server/wheelhouse",
      "stackemic-lsp==1.2.3",
    ],
  ]);
});

test(
  "a bootstrap Python without ensurepip can create the server environment",
  { skip: process.platform === "win32" && "the test wraps Python in a shell script" },
  () => {
    // Python drops PYTHONPATH before it runs ensurepip, so the test cannot hide the module.
    // This wrapper fails like a host without ensurepip: only `venv --without-pip` works.
    const blocked = temporaryDirectory("stackemic-no-ensurepip-");
    try {
      const python = path.join(blocked, "python");
      writeFileSync(
        python,
        [
          "#!/bin/sh",
          'case " $* " in',
          '  *" venv --without-pip "*) ;;',
          '  *" -m venv "*) echo "ensurepip is not available" >&2; exit 1 ;;',
          "esac",
          `exec ${hostPython()} "$@"`,
          "",
        ].join("\n"),
        { mode: 0o755 },
      );
      const withPip = spawnSync(python, ["-m", "venv", path.join(blocked, "with-pip")]);
      assert.notEqual(withPip.status, 0, "the wrapper must refuse an environment with pip");
      assert.equal(canCreateServerVenv(python), true);
    } finally {
      rmSync(blocked, { recursive: true, force: true });
    }
  },
);

test("a missing interpreter cannot create the server environment", () => {
  assert.equal(canCreateServerVenv("stackemic-missing-python-for-test"), false);
});

test("prepare mode fails once with the setup error and starts no server", () => {
  const extension = temporaryDirectory("stackemic-extension-");
  try {
    const result = spawnSync(
      launcherCommand[0],
      [
        ...launcherCommand.slice(1),
        "--prepare",
        "--extension-dir",
        extension,
        "--storage-dir",
        path.join(extension, "storage"),
        "--bootstrap-python",
        hostPython(),
      ],
      { encoding: "utf-8" },
    );
    assert.equal(result.status, 1);
    assert.equal(result.stdout, "");
    assert.match(result.stderr, /Bundled Stackemic LSP wheelhouse is missing/);
  } finally {
    rmSync(extension, { recursive: true, force: true });
  }
});

test("server preparation reports the launcher setup error as a ServerSetupError", async () => {
  const extension = temporaryDirectory("stackemic-extension-");
  try {
    await assert.rejects(
      prepareServerEnvironment(launcherCommand[0], [
        ...launcherCommand.slice(1),
        "--prepare",
        "--extension-dir",
        extension,
        "--storage-dir",
        path.join(extension, "storage"),
        "--bootstrap-python",
        hostPython(),
      ]),
      (error: unknown) =>
        error instanceof ServerSetupError &&
        /^Bundled Stackemic LSP wheelhouse is missing: /.test(error.message),
    );
  } finally {
    rmSync(extension, { recursive: true, force: true });
  }
});

test("server preparation returns the prepared server Python", async () => {
  const python = await prepareServerEnvironment(process.execPath, [
    "-e",
    'process.stdout.write(JSON.stringify({ python: "/storage/venv/bin/python" }) + "\\n")',
  ]);
  assert.equal(python, "/storage/venv/bin/python");
});

test("server preparation rejects output without a server Python", async () => {
  await assert.rejects(
    prepareServerEnvironment(process.execPath, ["-e", 'process.stdout.write("ready\\n")']),
    (error: unknown) =>
      error instanceof ServerSetupError && /did not report the server Python/.test(error.message),
  );
});
