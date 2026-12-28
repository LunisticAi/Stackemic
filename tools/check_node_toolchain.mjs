import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

export function npmVersionInvocation(platform = process.platform, env = process.env) {
  if (platform === "win32") {
    const configuredShell = env.ComSpec || env.COMSPEC;
    const command = typeof configuredShell === "string" && configuredShell.trim()
      ? configuredShell.trim()
      : "cmd.exe";
    return {
      command,
      args: ["/d", "/s", "/c", "npm --version"],
    };
  }
  return { command: "npm", args: ["--version"] };
}

export function readNpmVersion({
  platform = process.platform,
  env = process.env,
  execute = execFileSync,
} = {}) {
  const { command, args } = npmVersionInvocation(platform, env);
  return execute(command, args, { encoding: "utf8" }).trim();
}

export function assertSupported(name, version, minimum, nextMajor, contract) {
  const parts = version.split(".").map(Number);
  const floor = minimum.split(".").map(Number);
  const minimumComparison = parts.reduce(
    (result, value, index) => result || Math.sign(value - floor[index]),
    0,
  );
  const atLeastMinimum = minimumComparison >= 0;
  if (!atLeastMinimum || parts[0] >= nextMajor) {
    throw new Error(`${name} ${version} does not satisfy ${contract}.`);
  }
}

function main() {
  const manifests = [
    "packages/clients/typescript/package.json",
    "packages/adapters/webmcp/client/typescript/package.json",
    "packages/clients/plugins/tanstack/package.json",
    "packages/apps/devtools/package.json",
    "packages/apps/vscode/package.json",
  ].map((path) => JSON.parse(readFileSync(path, "utf8")));

  const engineContracts = new Set(
    manifests.map(({ engines }) => JSON.stringify({ node: engines.node, npm: engines.npm })),
  );
  if (engineContracts.size !== 1) {
    throw new Error("Node/npm engine contracts differ across JavaScript packages.");
  }

  const [{ engines }] = manifests;
  const nodeVersion = process.versions.node;
  const npmVersion = readNpmVersion();

  assertSupported("Node", nodeVersion, "24.18.0", 25, engines.node);
  assertSupported("npm", npmVersion, "11.5.1", 12, engines.npm);
  console.log(`Node ${nodeVersion} and npm ${npmVersion} satisfy repository engine contracts.`);
}

const isEntrypoint = process.argv[1]
  && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (isEntrypoint) main();
