import fs from 'node:fs/promises';
import path from 'node:path';
import envPaths from 'env-paths';
import os from 'node:os';

import fsSync from 'node:fs';
import type { CacheMeta, CachedProject } from './node-types.js';

const APP_NAME = 'stackemic';
const APP_AUTHOR = 'stackemic';
const PROJECTS_DIR = 'projects';
const ENV_CACHE_OVERRIDE = 'STACKEMIC_CACHE_DIR';
const ENV_RUNTIME_REGISTRY_OVERRIDE = 'STACKEMIC_RUNTIME_REGISTRY_DIR';
const RUNTIMES_DIR = 'runtimes';

function uniquePaths(paths: string[]): string[] {
  const seen = new Set<string>();
  const unique: string[] = [];
  for (const candidate of paths) {
    const resolved = path.resolve(candidate);
    if (seen.has(resolved)) continue;
    seen.add(resolved);
    unique.push(resolved);
  }
  return unique;
}

export function getCacheRoots(): string[] {
  const override = process.env[ENV_CACHE_OVERRIDE];
  if (override && override.trim()) {
    return [path.resolve(override)];
  }
  const paths = envPaths(APP_NAME, { suffix: '' });
  const primary = paths.cache; // e.g. ~/Library/Caches/stackemic on macOS
  const fallback = path.join(os.homedir(), '.cache', APP_NAME); // ~/.cache/stackemic
  return uniquePaths([primary, fallback]);
}

/**
 * Return the per-user folder of live runtime registrations.
 *
 * Every Stackemic runtime of the user registers here, whatever `STACKEMIC_CACHE_DIR`
 * the project uses for its artifacts. `STACKEMIC_RUNTIME_REGISTRY_DIR` moves the folder.
 */
export function getRuntimeRegistryDir(): string {
  const override = process.env[ENV_RUNTIME_REGISTRY_OVERRIDE];
  if (override && override.trim()) {
    return path.resolve(override);
  }
  return path.join(path.resolve(envPaths(APP_NAME, { suffix: '' }).cache), RUNTIMES_DIR);
}

export type RuntimeRegistration = { path: string; record: Record<string, unknown> };

/** Read every JSON registration of the runtime registry, in file name order. */
export async function listRuntimeRegistrations(): Promise<RuntimeRegistration[]> {
  const registryDir = getRuntimeRegistryDir();
  let filenames: string[];
  try {
    filenames = await fs.readdir(registryDir);
  } catch {
    return [];
  }
  const registrations = await Promise.all(
    filenames
      .filter((filename) => filename.endsWith('.json'))
      .sort()
      .map(async (filename) => {
        const registrationPath = path.join(registryDir, filename);
        return { path: registrationPath, record: await readJsonFile(registrationPath) };
      }),
  );
  return registrations.filter(
    (registration): registration is RuntimeRegistration => registration.record !== null,
  );
}

export function getCacheRoot(): string {
  const [primary, fallback] = getCacheRoots();
  try {
    fsSync.mkdirSync(primary, { recursive: true });
    return primary;
  } catch {}
  if (fallback) {
    try {
      fsSync.mkdirSync(fallback, { recursive: true });
      return fallback;
    } catch {}
  }
  return primary;
}

export function getProjectsDir(): string {
  return path.join(getCacheRoot(), PROJECTS_DIR);
}

export function getProjectsDirs(): string[] {
  return getCacheRoots().map((root) => path.join(root, PROJECTS_DIR));
}

async function readMetaFile(dir: string): Promise<CacheMeta | null> {
  const metaPath = path.join(dir, 'meta.json');
  try {
    const data = await fs.readFile(metaPath, 'utf8');
    const parsed = JSON.parse(data);
    if (parsed && typeof parsed === 'object' && parsed.artifacts) {
      return parsed as CacheMeta;
    }
  } catch (error: unknown) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
      console.warn(`stackemic-client: failed to read ${metaPath}:`, error);
    }
  }
  return null;
}

const META_READ_CONCURRENCY = 64;

async function readMetaFiles(dirs: string[]): Promise<Array<{ dir: string; meta: CacheMeta | null }>> {
  const results: Array<{ dir: string; meta: CacheMeta | null }> = [];
  for (let offset = 0; offset < dirs.length; offset += META_READ_CONCURRENCY) {
    const chunk = dirs.slice(offset, offset + META_READ_CONCURRENCY);
    results.push(...(await Promise.all(chunk.map(async (dir) => ({ dir, meta: await readMetaFile(dir) })))));
  }
  return results;
}

export async function listProjects(): Promise<CachedProject[]> {
  const entriesByKey = new Map<string, CachedProject>();
  for (const projectsDir of getProjectsDirs()) {
    try {
      const items = await fs.readdir(projectsDir, { withFileTypes: true });
      const dirs = items.filter((item) => item.isDirectory()).map((item) => path.join(projectsDir, item.name));
      for (const { dir, meta } of await readMetaFiles(dirs)) {
        if (!meta) continue;

        const key = String(meta.project_key ?? '').trim();
        if (!key) continue;
        const existing = entriesByKey.get(key);
        if (!existing) {
          entriesByKey.set(key, { directory: dir, meta });
          continue;
        }

        const existingUpdatedAt = Date.parse(existing.meta.updated_at ?? '1970-01-01T00:00:00Z');
        const nextUpdatedAt = Date.parse(meta.updated_at ?? '1970-01-01T00:00:00Z');
        if (nextUpdatedAt >= existingUpdatedAt) {
          entriesByKey.set(key, { directory: dir, meta });
        }
      }
    } catch (error: unknown) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
        console.warn(`stackemic-client: unable to inspect cache dir ${projectsDir}:`, error);
      }
    }
  }
  return [...entriesByKey.values()];
}

export function sortProjects(projects: CachedProject[]): CachedProject[] {
  return [...projects].sort((a, b) => {
    const at = Date.parse(a.meta.updated_at ?? '1970-01-01T00:00:00Z');
    const bt = Date.parse(b.meta.updated_at ?? '1970-01-01T00:00:00Z');
    return bt - at;
  });
}

export async function readJsonFile(filePath: string): Promise<Record<string, unknown> | null> {
  const maxAttempts = 5;
  const baseDelayMs = 50;
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      const contents = await fs.readFile(filePath, 'utf8');
      const parsed = JSON.parse(contents);
      if (parsed && typeof parsed === 'object') {
        return parsed as Record<string, unknown>;
      }
      return null;
    } catch (error: unknown) {
      const err = error as NodeJS.ErrnoException;
      if (err.code === 'ENOENT') {
        return null;
      }
      const isSyntaxError = err instanceof SyntaxError;
      const canRetry = isSyntaxError && attempt < maxAttempts;
      if (canRetry) {
        const delay = baseDelayMs * attempt;
        await new Promise((resolve) => setTimeout(resolve, delay));
        continue;
      }
      console.warn(`stackemic-client: failed to read JSON ${filePath}:`, err);
      return null;
    }
  }
  return null;
}

export async function writeFileAtomic(targetPath: string, content: string): Promise<void> {
  await fs.mkdir(path.dirname(targetPath), { recursive: true });
  const tempPath = path.join(
    path.dirname(targetPath),
    `.${path.basename(targetPath)}.${Date.now()}.${process.pid}.${Math.random().toString(16).slice(2)}.tmp`,
  );
  const handle = await fs.open(tempPath, 'w');
  try {
    await handle.writeFile(content, 'utf8');
    await handle.sync();
  } finally {
    await handle.close();
  }
  try {
    await fs.rename(tempPath, targetPath);
  } finally {
    await fs.unlink(tempPath).catch(() => undefined);
  }
}

export function getArtifactPath(project: CachedProject, kind: string): string | null {
  const artifact = project.meta.artifacts?.[kind];
  if (!artifact) return null;
  return path.resolve(project.directory, artifact.path);
}

export async function loadArtifactJson(project: CachedProject, kind: string): Promise<Record<string, unknown> | null> {
  const filePath = getArtifactPath(project, kind);
  if (!filePath) return null;
  return readJsonFile(filePath);
}
