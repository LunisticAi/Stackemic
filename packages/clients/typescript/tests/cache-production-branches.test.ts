import fsSync from 'node:fs';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  getArtifactPath,
  getCacheRoot,
  getCacheRoots,
  listProjects,
  loadArtifactJson,
  readJsonFile,
  sortProjects,
} from '../src/cache.js';
import type { CachedProject } from '../src/node-types.js';

describe('cache production branches', () => {
  const originalOverride = process.env.STACKEMIC_CACHE_DIR;

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    if (originalOverride === undefined) delete process.env.STACKEMIC_CACHE_DIR;
    else process.env.STACKEMIC_CACHE_DIR = originalOverride;
  });

  it('resolves platform roots and falls back when the primary cannot be created', () => {
    delete process.env.STACKEMIC_CACHE_DIR;
    const roots = getCacheRoots();
    expect(roots.length).toBeGreaterThanOrEqual(1);
    expect(new Set(roots).size).toBe(roots.length);

    const mkdir = vi.spyOn(fsSync, 'mkdirSync')
      .mockImplementationOnce(() => {
        throw new Error('primary unavailable');
      })
      .mockImplementation(() => undefined as never);
    expect(getCacheRoot()).toBe(roots[1] ?? roots[0]);
    expect(mkdir).toHaveBeenCalled();

    mkdir.mockReset();
    mkdir.mockImplementation(() => {
      throw new Error('all unavailable');
    });
    expect(getCacheRoot()).toBe(roots[0]);
  });

  it('deduplicates cached projects by key and retains the newest metadata', async () => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-branches-'));
    process.env.STACKEMIC_CACHE_DIR = root;
    const projects = path.join(root, 'projects');
    await fs.mkdir(path.join(projects, 'old'), { recursive: true });
    await fs.mkdir(path.join(projects, 'new'), { recursive: true });
    await fs.mkdir(path.join(projects, 'invalid'), { recursive: true });
    await fs.mkdir(path.join(projects, 'blank'), { recursive: true });
    await fs.writeFile(path.join(projects, 'plain-file'), 'ignored');
    await fs.writeFile(path.join(projects, 'old', 'meta.json'), JSON.stringify({
      project_key: 'same',
      updated_at: '2025-01-01T00:00:00Z',
      artifacts: {},
    }));
    await fs.writeFile(path.join(projects, 'new', 'meta.json'), JSON.stringify({
      project_key: 'same',
      updated_at: '2026-01-01T00:00:00Z',
      artifacts: {},
    }));
    await fs.writeFile(path.join(projects, 'invalid', 'meta.json'), '{bad');
    await fs.writeFile(path.join(projects, 'blank', 'meta.json'), JSON.stringify({
      project_key: ' ',
      artifacts: {},
    }));
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined);

    const result = await listProjects();
    expect(result).toHaveLength(1);
    expect(result[0].directory).toContain('/new');
    expect(warn).toHaveBeenCalled();
  });

  it('sorts projects and resolves available artifact paths', async () => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-artifacts-'));
    const artifactPath = path.join(root, 'strict.json');
    await fs.writeFile(artifactPath, JSON.stringify({ version: 3 }));
    const older = {
      directory: root,
      meta: {
        project_key: 'old',
        updated_at: '2024-01-01T00:00:00Z',
        artifacts: {},
      },
    } as CachedProject;
    const newer = {
      directory: root,
      meta: {
        project_key: 'new',
        updated_at: '2025-01-01T00:00:00Z',
        artifacts: { strict: { path: 'strict.json' } },
      },
    } as CachedProject;

    expect(sortProjects([older, newer]).map((project) => project.meta.project_key)).toEqual(['new', 'old']);
    expect(getArtifactPath(older, 'strict')).toBeNull();
    expect(getArtifactPath(newer, 'strict')).toBe(artifactPath);
    await expect(loadArtifactJson(older, 'strict')).resolves.toBeNull();
    await expect(loadArtifactJson(newer, 'strict')).resolves.toEqual({ version: 3 });
  });

  it('handles missing, primitive, and persistently malformed JSON', async () => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-json-'));
    await expect(readJsonFile(path.join(root, 'missing.json'))).resolves.toBeNull();

    const primitive = path.join(root, 'primitive.json');
    await fs.writeFile(primitive, '42');
    await expect(readJsonFile(primitive)).resolves.toBeNull();

    const malformed = path.join(root, 'malformed.json');
    await fs.writeFile(malformed, '{bad');
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    await expect(readJsonFile(malformed)).resolves.toBeNull();
    expect(warn).toHaveBeenCalledOnce();
  });
});
