import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

import { getProjectsDir, listProjects, writeFileAtomic } from '../src/cache.js';

const FIXED_TIME = '2024-01-01T00:00:00Z';

async function writeMeta(root: string, name: string, meta: unknown) {
  const dir = path.join(root, 'projects', name);
  await fs.mkdir(dir, { recursive: true });
  await fs.writeFile(path.join(dir, 'meta.json'), JSON.stringify(meta, null, 2));
}

describe('cache utilities', () => {
  let tempDir: string;

  beforeEach(async () => {
    tempDir = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-'));
    process.env.STACKEMIC_CACHE_DIR = tempDir;
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('lists projects with metadata', async () => {
    await writeMeta(tempDir, 'demo-1', {
      artifacts: {},
      updated_at: FIXED_TIME,
      project_root: '/tmp',
      project_key: 'demo-1',
    });
    const projects = await listProjects();
    expect(projects).toHaveLength(1);
    expect(projects[0].directory).toContain('demo-1');
    expect(projects[0].meta.project_root).toBe('/tmp');
    expect(getProjectsDir()).toContain(tempDir);
  });

  it('reads project metadata files concurrently and keeps the newest entry per key', async () => {
    for (let index = 0; index < 120; index += 1) {
      await writeMeta(tempDir, `proj-${String(index).padStart(3, '0')}`, {
        artifacts: {},
        updated_at: `2024-01-01T00:00:${String(index % 60).padStart(2, '0')}Z`,
        project_root: '/tmp',
        project_key: index < 60 ? 'shared' : `proj-${index}`,
      });
    }
    const originalReadFile = fs.readFile.bind(fs);
    let inFlight = 0;
    let maxInFlight = 0;
    vi.spyOn(fs, 'readFile').mockImplementation((async (...args: Parameters<typeof fs.readFile>) => {
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      try {
        return await originalReadFile(...args);
      } finally {
        inFlight -= 1;
      }
    }) as typeof fs.readFile);

    const projects = await listProjects();
    expect(maxInFlight).toBeGreaterThan(1);
    expect(projects).toHaveLength(61);
    const shared = projects.find((project) => project.meta.project_key === 'shared');
    expect(shared?.meta.updated_at).toBe('2024-01-01T00:00:59Z');
  });

  it('handles concurrent atomic writes to the same target path', async () => {
    const target = path.join(tempDir, 'projects', 'demo-atomic', 'meta.json');
    await Promise.all([
      writeFileAtomic(target, JSON.stringify({ value: 'a' })),
      writeFileAtomic(target, JSON.stringify({ value: 'b' })),
    ]);

    const finalPayload = JSON.parse(await fs.readFile(target, 'utf8')) as { value: string };
    expect(['a', 'b']).toContain(finalPayload.value);
    await expect(fs.stat(`${target}.tmp`)).rejects.toMatchObject({ code: 'ENOENT' });
  });
});
