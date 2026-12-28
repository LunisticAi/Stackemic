import assert from "node:assert/strict";
import test from "node:test";
import {
  BoundedResultHistory,
  DOCUMENT_COMMANDS,
  executeTypedCommand,
  parseCommandResult,
  resultDocument,
  StackemicCommandError,
} from "../src/commandResults";

const route = {
  id: "users.list",
  owner: "Users",
  methodName: "list",
  path: "/users",
  httpMethod: "GET",
  policies: ["authenticated"],
  health: "active",
  source: { uri: "file:///work/users.py", line: 20, character: 4 },
};

test("declares one typed result contract for every document command", () => {
  assert.deepEqual(
    Object.values(DOCUMENT_COMMANDS).map(({ id, resultKind, requiresPosition }) => [
      id,
      resultKind,
      requiresPosition,
    ]),
    [
      ["stackemic.showRoutes", "routes", false],
      ["stackemic.showStackemicConfig", "json", false],
      ["stackemic.explainEndpoint", "markdown", true],
      ["stackemic.showMetadataSnapshot", "json", false],
      ["stackemic.refreshMetadata", "refresh", false],
    ],
  );
});

test("executes exact LSP command and returns validated structured routes", async () => {
  const requests: Array<[string, unknown]> = [];
  const client = {
    sendRequest: async (method: string, params: unknown) => {
      requests.push([method, params]);
      return { kind: "routes", title: "Application routes", routes: [route] };
    },
  };
  const payload = { uri: "file:///work/users.py", text: "class Users: ...", path: "/work/users.py" };

  const result = await executeTypedCommand(client, "stackemic.showRoutes", [payload]);

  assert.deepEqual(requests, [["workspace/executeCommand", {
    command: "stackemic.showRoutes",
    arguments: [payload],
  }]]);
  assert.deepEqual(result, { kind: "routes", title: "Application routes", routes: [route] });
});

test("turns typed JSON and Markdown results into readable documents", () => {
  const jsonResult = parseCommandResult("stackemic.showStackemicConfig", {
    kind: "json",
    title: "Stackemic Configuration",
    value: { application: "shop.app", modes: ["single"] },
  });
  assert.equal(jsonResult.kind, "json");
  if (jsonResult.kind !== "json") {
    assert.fail("expected JSON result");
  }
  assert.deepEqual(resultDocument(jsonResult), {
    title: "Stackemic Configuration",
    language: "json",
    contents: '{\n  "application": "shop.app",\n  "modes": [\n    "single"\n  ]\n}\n',
  });

  const markdownResult = parseCommandResult("stackemic.explainEndpoint", {
    kind: "markdown",
    title: "Users.create",
    markdown: "**POST** `/users`\n\nCreates a user.",
  });
  assert.equal(markdownResult.kind, "markdown");
  if (markdownResult.kind !== "markdown") {
    assert.fail("expected Markdown result");
  }
  assert.deepEqual(resultDocument(markdownResult), {
    title: "Users.create",
    language: "markdown",
    contents: "# Users.create\n\n**POST** `/users`\n\nCreates a user.\n",
  });
});

test("returns refresh data for notification and status hooks", () => {
  assert.deepEqual(parseCommandResult("stackemic.refreshMetadata", {
    kind: "refresh",
    message: "Metadata refreshed for 3 documents",
    documentCount: 3,
  }), {
    kind: "refresh",
    message: "Metadata refreshed for 3 documents",
    documentCount: 3,
  });
});

test("raises actionable typed LSP failures without rendering them as documents", () => {
  assert.throws(
    () => parseCommandResult("stackemic.showMetadataSnapshot", {
      kind: "error",
      code: "STACKEMIC_METADATA_SOURCE_MISSING",
      message: "Configure a metadata module for this workspace",
    }),
    (error) => error instanceof StackemicCommandError
      && error.code === "STACKEMIC_METADATA_SOURCE_MISSING"
      && error.message === "Configure a metadata module for this workspace",
  );
});

test("rejects legacy and malformed command results", () => {
  assert.throws(
    () => parseCommandResult("stackemic.showRoutes", "# Stackemic routes"),
    /invalid command result/,
  );
  assert.throws(
    () => parseCommandResult("stackemic.showRoutes", {
      kind: "routes",
      title: "Routes",
      routes: [{ ...route, source: { ...route.source, line: -1 } }],
    }),
    /invalid route source line/,
  );
  assert.throws(
    () => parseCommandResult("stackemic.explainEndpoint", {
      kind: "json",
      title: "Wrong result",
      value: {},
    }),
    /requires markdown/,
  );
  assert.throws(
    () => parseCommandResult("stackemic.refreshMetadata", {
      kind: "refresh",
      message: "Refreshed",
      documentCount: -1,
    }),
    /invalid refresh document count/,
  );
});

test("bounds virtual result history and supports close and disposal cleanup", () => {
  const history = new BoundedResultHistory<string>(2);
  assert.equal(history.set("first", "one"), undefined);
  history.set("second", "two");
  assert.equal(history.set("third", "three"), "first");
  assert.equal(history.get("first"), undefined);
  assert.equal(history.get("second"), "two");
  history.delete("second");
  assert.equal(history.size, 1);
  history.clear();
  assert.equal(history.size, 0);
  assert.throws(() => new BoundedResultHistory(0), /positive integer/);
});
