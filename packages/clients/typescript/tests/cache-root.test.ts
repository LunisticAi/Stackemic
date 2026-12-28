import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.unmock('env-paths');
vi.unmock('node:os');

async function writeMeta(root: string, name: string, updatedAt: string) {
  const dir = path.join(root, 'projects', name);
  await fs.mkdir(dir, { recursive: true });
  await fs.writeFile(
    path.join(dir, 'meta.json'),
      JSON.stringify({
        key: name,
        project_key: name,
        artifacts: {},
        updated_at: updatedAt,
        project_root: `/tmp/${name}`,
    }),
    'utf8',
  );
}

describe('cache roots', () => {
  afterEach(() => {
    delete process.env.STACKEMIC_CACHE_DIR;
    delete process.env.STACKEMIC_RUNTIME_REGISTRY_DIR;
    vi.resetModules();
  });

  it('keeps the runtime registry in the user cache when the cache directory is overridden', async () => {
    const fakePrimary = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-primary-'));
    vi.doMock('env-paths', () => ({
      default: () => ({ cache: fakePrimary }),
    }));
    process.env.STACKEMIC_CACHE_DIR = path.join(fakePrimary, 'project-cache');

    const { getRuntimeRegistryDir } = await import('../src/cache.js');

    expect(getRuntimeRegistryDir()).toBe(path.join(fakePrimary, 'runtimes'));
  });

  it('uses the runtime registry override', async () => {
    const override = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-registry-'));
    process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = override;

    const { getRuntimeRegistryDir } = await import('../src/cache.js');

    expect(getRuntimeRegistryDir()).toBe(path.resolve(override));
  });

  it('lists the readable JSON registrations of the runtime registry', async () => {
    const override = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-registry-'));
    process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = override;
    await fs.writeFile(path.join(override, 'b.json'), JSON.stringify({ instance_id: 'b:2' }));
    await fs.writeFile(path.join(override, 'a.json'), JSON.stringify({ instance_id: 'a:1' }));
    await fs.writeFile(path.join(override, 'notes.txt'), 'ignored');
    await fs.writeFile(path.join(override, 'missing-value.json'), 'null');

    const { listRuntimeRegistrations } = await import('../src/cache.js');

    expect(await listRuntimeRegistrations()).toEqual([
      { path: path.join(override, 'a.json'), record: { instance_id: 'a:1' } },
      { path: path.join(override, 'b.json'), record: { instance_id: 'b:2' } },
    ]);
  });

  it('returns both primary and fallback cache roots when no override is set', async () => {
    const fakePrimary = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-primary-'));
    const fakeHome = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-home-'));
    const fakeFallback = path.join(fakeHome, '.cache', 'stackemic');

    vi.doMock('env-paths', () => ({
      default: () => ({ cache: fakePrimary }),
    }));
    vi.doMock('node:os', () => ({
      default: { homedir: () => fakeHome },
    }));

    const { getCacheRoot, getCacheRoots, getProjectsDir, getProjectsDirs } = await import('../src/cache.js');

    expect(getCacheRoot()).toBe(fakePrimary);
    expect(getCacheRoots()).toEqual([fakePrimary, fakeFallback]);
    expect(getProjectsDir()).toBe(path.join(fakePrimary, 'projects'));
    expect(getProjectsDirs()).toEqual([
      path.join(fakePrimary, 'projects'),
      path.join(fakeFallback, 'projects'),
    ]);
  });

  it('merges projects across all cache roots and keeps the freshest duplicate', async () => {
    const fakePrimary = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-primary-'));
    const fakeHome = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-home-'));
    const fakeFallback = path.join(fakeHome, '.cache', 'stackemic');

    await writeMeta(fakePrimary, 'primary-only', '2026-04-02T10:00:00Z');
    await writeMeta(fakeFallback, 'fallback-only', '2026-04-02T11:00:00Z');
    await writeMeta(fakePrimary, 'shared-project', '2026-04-02T09:00:00Z');
    await writeMeta(fakeFallback, 'shared-project', '2026-04-02T12:00:00Z');

    vi.doMock('env-paths', () => ({
      default: () => ({ cache: fakePrimary }),
    }));
    vi.doMock('node:os', () => ({
      default: { homedir: () => fakeHome },
    }));

    const { listProjects } = await import('../src/cache.js');
    const projects = await listProjects();

    expect(projects).toHaveLength(3);
    expect(projects.map((project) => project.meta.project_key).sort()).toEqual([
      'fallback-only',
      'primary-only',
      'shared-project',
    ]);
    const shared = projects.find((project) => project.meta.project_key === 'shared-project');
    expect(shared?.directory).toContain(path.join('.cache', 'stackemic', 'projects', 'shared-project'));
    expect(shared?.meta.updated_at).toBe('2026-04-02T12:00:00Z');
  });
});
