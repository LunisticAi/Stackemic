import assert from "node:assert/strict";
import test from "node:test";
import {
  resolveCommandDocument,
  type CommandDocument,
  type CommandTargetHost,
  type CommandWorkspaceFolder,
} from "../src/commandTargets";

const one: CommandWorkspaceFolder = { uri: "file:///work/one", name: "one", path: "/work/one" };
const two: CommandWorkspaceFolder = { uri: "file:///work/two", name: "two", path: "/work/two" };
const oneDocument: CommandDocument = {
  uri: "file:///work/one/app.py",
  path: "/work/one/app.py",
  text: "app = Stackemic(...)\n",
};
const twoDocument: CommandDocument = {
  uri: "file:///work/two/api.py",
  path: "/work/two/api.py",
  text: "api = Stackemic(...)\n",
};

function host(overrides: Partial<CommandTargetHost> = {}): CommandTargetHost {
  const documents = new Map([
    [oneDocument.uri, oneDocument],
    [twoDocument.uri, twoDocument],
  ]);
  return {
    activePythonDocument: () => undefined,
    openPythonDocument: async (uri) => documents.get(uri),
    folderForUri: (uri) => uri.startsWith(one.uri) ? one : uri.startsWith(two.uri) ? two : undefined,
    workspaceFolders: () => [one, two],
    selectWorkspaceFolder: async () => undefined,
    openPythonDocuments: () => [],
    findPythonDocumentUris: async () => [],
    selectPythonDocument: async (_folder, uris) => uris[0],
    ...overrides,
  };
}

test("uses an explicit source document before active-editor or workspace selection", async () => {
  let selectedFolders = 0;
  const result = await resolveCommandDocument(host({
    activePythonDocument: () => twoDocument,
    selectWorkspaceFolder: async () => {
      selectedFolders += 1;
      return two;
    },
  }), oneDocument.uri);

  assert.deepEqual(result, oneDocument);
  assert.equal(selectedFolders, 0);
});

test("uses active Python document when it belongs to a workspace", async () => {
  const result = await resolveCommandDocument(host({ activePythonDocument: () => twoDocument }));
  assert.deepEqual(result, twoDocument);
});

test("asks for workspace and file when no editor is active in a multi-root workspace", async () => {
  const events: string[] = [];
  const result = await resolveCommandDocument(host({
    selectWorkspaceFolder: async (folders) => {
      events.push(`folders:${folders.map((folder) => folder.name).join(",")}`);
      return two;
    },
    openPythonDocuments: (folder) => {
      events.push(`open:${folder.name}`);
      return [
        { ...twoDocument, uri: "file:///work/two/other.py", path: "/work/two/other.py" },
        twoDocument,
      ];
    },
    selectPythonDocument: async (folder, uris) => {
      events.push(`files:${folder.name}:${uris.length}`);
      return twoDocument.uri;
    },
  }));

  assert.deepEqual(result, twoDocument);
  assert.deepEqual(events, ["folders:one,two", "open:two", "files:two:2"]);
});

test("discovers Python files when selected workspace has no open documents", async () => {
  const result = await resolveCommandDocument(host({
    workspaceFolders: () => [one],
    findPythonDocumentUris: async (folder) => {
      assert.equal(folder, one);
      return [oneDocument.uri];
    },
  }));
  assert.deepEqual(result, oneDocument);
});

test("returns no target when workspace selection is cancelled", async () => {
  assert.equal(await resolveCommandDocument(host()), undefined);
});

test("reports an actionable error when selected workspace has no Python file", async () => {
  await assert.rejects(
    resolveCommandDocument(host({ workspaceFolders: () => [one] })),
    /No Python file was found in one/,
  );
});
