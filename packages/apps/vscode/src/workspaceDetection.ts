export type WorkspaceEnablementMode = "auto" | "on" | "off";

export interface WorkspaceDetectionSettings {
  metadataModule?: string;
  metadataArtifactsPath?: string;
}

export type ProjectSearchEntryType = "file" | "directory" | "other";

/** Reads a workspace folder by POSIX paths relative to its root; `""` is the root. */
export interface ProjectSearchIO {
  readDirectory(relativePath: string): Promise<Array<[string, ProjectSearchEntryType]>>;
  readFile(relativePath: string): Promise<string | undefined>;
}

/** Folder levels below the workspace folder root that the project search reads. */
export const PROJECT_SEARCH_DEPTH = 2;

const PYPROJECT = "pyproject.toml";
const SKIPPED_FOLDERS = new Set([
  "__pycache__",
  "build",
  "dist",
  "env",
  "node_modules",
  "site-packages",
  "trees",
  "venv",
]);
const DISTRIBUTION = String.raw`stackemic(?:-[a-z0-9]+)*`;
const DEPENDENCY_KEY = new RegExp(String.raw`^[ \t]*["']?${DISTRIBUTION}["']?[ \t]*=`, "im");
const DEPENDENCY_STRING = new RegExp(
  String.raw`["']${DISTRIBUTION}(?=[\s\[<>=!~;@"'])[^"']*["']`,
  "i",
);
const TOOL_TABLE = /^\[tool\.stackemic(?:\.|\])/im;

/** True when a pyproject declares a Stackemic distribution or a `[tool.stackemic]` table. */
export function declaresStackemic(pyproject: string): boolean {
  const content = pyproject
    .split(/\r?\n/)
    .map((line) => line.replace(/(^|\s)#.*$/, ""))
    .join("\n");
  return (
    DEPENDENCY_KEY.test(content) || TOOL_TABLE.test(content) || DEPENDENCY_STRING.test(content)
  );
}

function joinRelative(parent: string, name: string): string {
  return parent ? `${parent}/${name}` : name;
}

function searchable(name: string): boolean {
  return !name.startsWith(".") && !SKIPPED_FOLDERS.has(name);
}

async function readEntries(
  io: ProjectSearchIO,
  folder: string,
): Promise<Array<[string, ProjectSearchEntryType]>> {
  try {
    return await io.readDirectory(folder);
  } catch {
    return [];
  }
}

async function declaresStackemicProject(io: ProjectSearchIO, folder: string): Promise<boolean> {
  try {
    const content = await io.readFile(joinRelative(folder, PYPROJECT));
    return content !== undefined && declaresStackemic(content);
  } catch {
    return false;
  }
}

/**
 * Returns the relative folder of the shallowest Stackemic `pyproject.toml`, searching
 * level by level in name order. Hidden folders, environments, dependency folders,
 * build output, and `trees` worktrees are skipped.
 */
export async function findStackemicProject(io: ProjectSearchIO): Promise<string | undefined> {
  let level = [""];
  for (let depth = 0; depth <= PROJECT_SEARCH_DEPTH && level.length; depth += 1) {
    const listings = await Promise.all(level.map((folder) => readEntries(io, folder)));
    const next: string[] = [];
    for (const [index, folder] of level.entries()) {
      const entries = listings[index];
      const hasPyproject = entries.some(([name, type]) => name === PYPROJECT && type === "file");
      if (hasPyproject && (await declaresStackemicProject(io, folder))) {
        return folder;
      }
      next.push(
        ...entries
          .filter(([name, type]) => type === "directory" && searchable(name))
          .map(([name]) => joinRelative(folder, name)),
      );
    }
    level = next.sort();
  }
  return undefined;
}

/** Decides whether a workspace folder runs a language server; `project` is the detected project folder. */
export function workspaceIsEnabled(
  mode: WorkspaceEnablementMode,
  settings: WorkspaceDetectionSettings,
  project: string | undefined,
): boolean {
  if (mode === "on") {
    return true;
  }
  if (mode === "off") {
    return false;
  }
  return Boolean(
    settings.metadataModule?.trim() ||
      settings.metadataArtifactsPath?.trim() ||
      project !== undefined,
  );
}
