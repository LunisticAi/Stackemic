import assert from "node:assert/strict";
import test from "node:test";
import { graphStatusView, type GraphStatus } from "../src/graphStatus";

const loaded: GraphStatus = { state: "loaded", message: "The app graph is loaded.", application: "shop" };
const failed: GraphStatus = {
  state: "not_loaded",
  message: "The app graph did not load: ModuleNotFoundError: No module named 'payments'",
  application: null,
};
const none: GraphStatus = { state: "none", message: "No Stackemic app is configured or found.", application: null };

test("a loaded graph names the app", () => {
  assert.deepEqual(graphStatusView([loaded]), {
    text: "$(check) Stackemic",
    tooltip: "App shop: graph loaded",
    phase: "ready-metadata",
  });
});

test("a graph that did not load says so in the status bar with the cause", () => {
  assert.deepEqual(graphStatusView([loaded, failed]), {
    text: "$(warning) Stackemic: graph not loaded",
    tooltip: failed.message,
    phase: "ready-source",
  });
});

test("without an app the editor runs source analysis only", () => {
  assert.deepEqual(graphStatusView([none]), {
    text: "$(check) Stackemic",
    tooltip: "No app graph: source analysis only",
    phase: "ready-source",
  });
});
