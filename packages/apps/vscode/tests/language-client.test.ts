import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { DOCUMENT_COMMANDS } from "../src/commandResults";
import { installFakeVscode } from "./support/fakeVscode";

const fakeVscode = installFakeVscode();
const packageRoot = path.resolve(__dirname, "..");
const repoRoot = path.resolve(packageRoot, "../../..");

/** The command IDs the Stackemic language server announces in `executeCommandProvider`. */
function serverCommands(): string[] {
  const source = readFileSync(
    path.join(repoRoot, "packages/tooling/language-server/src/stackemic_lsp/features/commands.py"),
    "utf-8",
  );
  const block = source.match(/^COMMANDS = \(([\s\S]*?)^\)/m);
  assert.ok(block, "missing COMMANDS in stackemic_lsp/features/commands.py");
  return [...block[1].matchAll(/"([^"]+)"/g)].map((match) => match[1]);
}

const serverCapabilities = {
  executeCommandProvider: { commands: serverCommands() },
};

function serverOptions() {
  return { command: process.execPath, args: ["-e", ""] };
}

async function stockClient() {
  return (await import("vscode-languageclient/node")).LanguageClient;
}

async function stackemicClient() {
  return (await import("../src/languageClient")).StackemicLanguageClient;
}

function registerExtensionCommands(): void {
  for (const command of Object.keys(DOCUMENT_COMMANDS)) {
    fakeVscode.registerCommand(command);
  }
}

test("the server announces the same command IDs that the extension registers", () => {
  const contributed = (
    JSON.parse(readFileSync(path.join(packageRoot, "package.json"), "utf-8")) as {
      contributes: { commands: Array<{ command: string }> };
    }
  ).contributes.commands.map((entry) => entry.command);
  assert.deepEqual([...serverCommands()].sort(), Object.keys(DOCUMENT_COMMANDS).sort());
  for (const command of serverCommands()) {
    assert.equal(contributed.includes(command), true, `${command} is not contributed`);
  }
});

test("the stock language client re-registers server commands and fails", async () => {
  installFakeVscode();
  registerExtensionCommands();
  const LanguageClient = await stockClient();
  const client = new LanguageClient("stock", "Stock", serverOptions(), {});
  const feature = client.getFeature("workspace/executeCommand");
  assert.ok(feature, "the stock client must own an executeCommand feature");
  assert.throws(
    () => feature.initialize(serverCapabilities, undefined),
    /command 'stackemic\.showRoutes' already exists/,
  );
});

test("the Stackemic language client does not register server commands", async () => {
  installFakeVscode();
  registerExtensionCommands();
  const StackemicLanguageClient = await stackemicClient();
  const client = new StackemicLanguageClient("stackemic", "Stackemic", serverOptions(), {});
  assert.equal(client.getFeature("workspace/executeCommand"), undefined);
  assert.deepEqual([...fakeVscode.commands.keys()].sort(), Object.keys(DOCUMENT_COMMANDS).sort());
});

test("two workspace folders run two Stackemic language clients", async () => {
  installFakeVscode();
  registerExtensionCommands();
  const StackemicLanguageClient = await stackemicClient();
  const first = new StackemicLanguageClient("first", "First", serverOptions(), {});
  const second = new StackemicLanguageClient("second", "Second", serverOptions(), {});
  assert.equal(first.getFeature("workspace/executeCommand"), undefined);
  assert.equal(second.getFeature("workspace/executeCommand"), undefined);
});

test("the Stackemic language client keeps the other language features", async () => {
  installFakeVscode();
  const StackemicLanguageClient = await stackemicClient();
  const client = new StackemicLanguageClient("stackemic", "Stackemic", serverOptions(), {});
  for (const method of [
    "textDocument/didOpen",
    "textDocument/hover",
    "textDocument/completion",
    "textDocument/codeAction",
    "textDocument/semanticTokens",
  ] as const) {
    assert.ok(client.getFeature(method as "textDocument/hover"), `${method} is missing`);
  }
});

test("the extension creates its language clients from the Stackemic client", () => {
  const source = readFileSync(path.join(packageRoot, "src", "server.ts"), "utf-8");
  assert.equal(source.includes("new StackemicLanguageClient("), true);
  assert.equal(/new LanguageClient\(/.test(source), false);
});
