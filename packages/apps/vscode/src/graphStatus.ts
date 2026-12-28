/** The app graph state that the language server reports with `stackemic/graphStatus`. */
export interface GraphStatus {
  state: "loaded" | "not_loaded" | "none";
  message: string;
  application: string | null;
}

export const GRAPH_STATUS_NOTIFICATION = "stackemic/graphStatus";

export interface GraphStatusView {
  text: string;
  tooltip: string;
  phase: "ready-metadata" | "ready-source";
}

/** The status bar for the graph states of the running folders; a failure wins. */
export function graphStatusView(states: readonly GraphStatus[]): GraphStatusView {
  const failed = states.find((status) => status.state === "not_loaded");
  if (failed) {
    return {
      text: "$(warning) Stackemic: graph not loaded",
      tooltip: failed.message,
      phase: "ready-source",
    };
  }
  const loaded = states.filter((status) => status.state === "loaded");
  if (loaded.length && loaded.length === states.length) {
    return {
      text: "$(check) Stackemic",
      tooltip: loaded
        .map((status) => `App ${status.application ?? "unnamed"}: graph loaded`)
        .join("\n"),
      phase: "ready-metadata",
    };
  }
  return {
    text: "$(check) Stackemic",
    tooltip: "No app graph: source analysis only",
    phase: "ready-source",
  };
}
