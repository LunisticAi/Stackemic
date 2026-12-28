import assert from "node:assert/strict";
import test from "node:test";
import {
  declaresStackemic,
  findStackemicProject,
  PROJECT_SEARCH_DEPTH,
  type ProjectSearchIO,
  workspaceIsEnabled,
} from "../src/workspaceDetection";

const STACKEMIC_PYPROJECT = '[project]\ndependencies = ["stackemic-core"]';

function fakeTree(files: Record<string, string>, unreadable: string[] = []): ProjectSearchIO {
  return {
    async readDirectory(relativePath) {
      if (unreadable.includes(relativePath)) {
        throw new Error(`cannot read ${relativePath}`);
      }
      const prefix = relativePath ? `${relativePath}/` : "";
      const entries = new Map<string, "file" | "directory">();
      for (const file of Object.keys(files)) {
        if (!file.startsWith(prefix)) {
          continue;
        }
        const [name, ...rest] = file.slice(prefix.length).split("/");
        entries.set(name, rest.length ? "directory" : "file");
      }
      return [...entries];
    },
    async readFile(relativePath) {
      return files[relativePath];
    },
  };
}

test("explicit workspace enablement overrides automatic detection", () => {
  assert.equal(workspaceIsEnabled("on", {}, undefined), true);
  assert.equal(workspaceIsEnabled("off", { metadataModule: "shop.app" }, ""), false);
});

test("automatic mode recognizes configured metadata and a detected project", () => {
  assert.equal(workspaceIsEnabled("auto", { metadataModule: "shop.app" }, undefined), true);
  assert.equal(workspaceIsEnabled("auto", { metadataArtifactsPath: "build/meta" }, undefined), true);
  assert.equal(workspaceIsEnabled("auto", {}, ""), true);
  assert.equal(workspaceIsEnabled("auto", {}, "backend"), true);
  assert.equal(workspaceIsEnabled("auto", { metadataModule: "  " }, undefined), false);
});

test("Stackemic declarations include every Stackemic distribution", () => {
  for (const pyproject of [
    '[project]\ndependencies = ["stackemic>=0.3"]',
    '[project]\ndependencies = ["stackemic[mcp]>=0.3"]',
    STACKEMIC_PYPROJECT,
    '[project]\ndependencies = [\n    "starlette",\n    "stackemic-starlette>=0.3,<0.4",\n]',
    '[project]\ndependencies = ["stackemic-core ; python_version >= \'3.11\'"]',
    '[tool.uv.sources]\nstackemic = { path = "../Stackemic" }',
    '[tool.uv.sources]\nstackemic-core = { path = "../Stackemic/packages/stackemic" }',
    "[tool.stackemic]\napp = \"shop.app:app\"",
    "[tool.stackemic.metadata]\nmodule = \"shop.app\"",
  ]) {
    assert.equal(declaresStackemic(pyproject), true, pyproject);
  }
});

test("Stackemic declarations ignore unrelated names and comments", () => {
  for (const pyproject of [
    '[project]\ndependencies = ["starlette"]',
    "# mentions stack mechanics only",
    '[project]\ndependencies = ["stackemical>=1"]',
    '[project]\ndependencies = ["notstackemic-core"]',
    '[project]\ndependencies = ["starlette"]  # "stackemic-core" later',
    "[tool.stackemical]\nvalue = 1",
  ]) {
    assert.equal(declaresStackemic(pyproject), false, pyproject);
  }
});

test("project search prefers the workspace folder root", async () => {
  const project = await findStackemicProject(
    fakeTree({
      "pyproject.toml": STACKEMIC_PYPROJECT,
      "backend/pyproject.toml": STACKEMIC_PYPROJECT,
    }),
  );
  assert.equal(project, "");
});

test("project search finds a Stackemic project in a subfolder", async () => {
  const project = await findStackemicProject(
    fakeTree({
      "package.json": "{}",
      "web/pyproject.toml": '[project]\ndependencies = ["starlette"]',
      "backend/pyproject.toml": STACKEMIC_PYPROJECT,
    }),
  );
  assert.equal(project, "backend");
});

test("project search ignores an unrelated root pyproject", async () => {
  const project = await findStackemicProject(
    fakeTree({
      "pyproject.toml": '[project]\ndependencies = ["starlette"]',
      "services/api/pyproject.toml": STACKEMIC_PYPROJECT,
    }),
  );
  assert.equal(project, "services/api");
});

test("project search picks the shallowest project, then the first name", async () => {
  assert.equal(
    await findStackemicProject(
      fakeTree({
        "a/nested/pyproject.toml": STACKEMIC_PYPROJECT,
        "z/pyproject.toml": STACKEMIC_PYPROJECT,
      }),
    ),
    "z",
  );
  assert.equal(
    await findStackemicProject(
      fakeTree({
        "b/pyproject.toml": STACKEMIC_PYPROJECT,
        "a/pyproject.toml": STACKEMIC_PYPROJECT,
      }),
    ),
    "a",
  );
});

test("project search stops at the search depth", async () => {
  assert.equal(PROJECT_SEARCH_DEPTH, 2);
  assert.equal(
    await findStackemicProject(fakeTree({ "a/b/c/pyproject.toml": STACKEMIC_PYPROJECT })),
    undefined,
  );
});

test("project search skips environments, dependencies, build output, and trees", async () => {
  for (const folder of [
    ".venv",
    ".git",
    "node_modules",
    "venv",
    "env",
    "__pycache__",
    "build",
    "dist",
    "site-packages",
    "trees",
  ]) {
    assert.equal(
      await findStackemicProject(
        fakeTree({ [`${folder}/pyproject.toml`]: STACKEMIC_PYPROJECT }),
      ),
      undefined,
      folder,
    );
    assert.equal(
      await findStackemicProject(
        fakeTree({ [`app/${folder}/pyproject.toml`]: STACKEMIC_PYPROJECT }),
      ),
      undefined,
      `app/${folder}`,
    );
  }
});

test("project search continues past unreadable folders", async () => {
  const project = await findStackemicProject(
    fakeTree(
      {
        "locked/pyproject.toml": STACKEMIC_PYPROJECT,
        "open/pyproject.toml": STACKEMIC_PYPROJECT,
      },
      ["locked"],
    ),
  );
  assert.equal(project, "open");
  assert.equal(await findStackemicProject(fakeTree({}, [""])), undefined);
});
