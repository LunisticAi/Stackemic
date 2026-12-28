import assert from "node:assert/strict";
import test from "node:test";
import { buildRuntimeArgs } from "../src/serverConfig";

test("builds isolated runtime arguments for each workspace root", () => {
  const first = buildRuntimeArgs("/work/one", {
    extraArgs: ["--log-level", "debug"],
    metadataModule: "one.app",
    metadataImportPaths: ["src", "vendor"],
    metadataSymbol: "api",
    metadataTimeoutMs: 2500,
    metadataArtifactsPath: ".stackemic/one",
    metadataPython: "/work/one/.venv/bin/python",
  });
  const second = buildRuntimeArgs("/work/two", {
    extraArgs: [],
    metadataModule: "two.app",
    metadataImportPaths: ["lib"],
    metadataSymbol: "orbit",
    metadataTimeoutMs: 5000,
    metadataArtifactsPath: "",
    metadataPython: "",
  });

  assert.deepEqual(first, [
    "--log-level",
    "debug",
    "--stdio",
    "--project-root",
    "/work/one",
    "--metadata.module",
    "one.app",
    "--metadata.importPath",
    "src",
    "--metadata.importPath",
    "vendor",
    "--metadata.symbol",
    "api",
    "--metadata.timeoutMs",
    "2500",
    "--metadata.artifactsPath",
    ".stackemic/one",
    "--metadata.python",
    "/work/one/.venv/bin/python",
  ]);
  assert.equal(second.includes("/work/one"), false);
  assert.equal(second.includes("--metadata.python"), false);
  assert.equal(second.includes("two.app"), true);
  assert.equal(second.includes("--metadata.artifactsPath"), false);
});

test("drops empty import roots and applies metadata defaults", () => {
  assert.deepEqual(
    buildRuntimeArgs("/work/app", {
      extraArgs: [],
      metadataModule: "",
      metadataImportPaths: ["", "src", "  "],
      metadataSymbol: "",
      metadataTimeoutMs: 0,
      metadataArtifactsPath: "",
      metadataPython: "  ",
    }),
    [
      "--stdio",
      "--project-root",
      "/work/app",
      "--metadata.importPath",
      "src",
      "--metadata.symbol",
      "app",
      "--metadata.timeoutMs",
      "10000",
    ],
  );
});
