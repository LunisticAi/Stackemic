import { createHash } from 'node:crypto';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

import { afterEach, describe, expect, it, vi } from 'vitest';

import { fetchStrictArtifactsFromUrl, loadStrictArtifactsFromUrl } from '../src/artifacts.js';
import { loadStrictArtifactsV3 } from '../src/auto-browser.js';
import { ensureGeneratedClient } from '../src/auto-sync.js';
import { loadArtifactsForProjectKey } from '../src/project-cache.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

describe('artifact source production branches', () => {
  const originalFetch = globalThis.fetch;
  const originalOverride = process.env.STACKEMIC_CACHE_DIR;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    delete (globalThis as Record<string, unknown>).window;
    delete process.env.STACKEMIC_DISABLE_AUTO_SYNC;
    if (originalOverride === undefined) delete process.env.STACKEMIC_CACHE_DIR;
    else process.env.STACKEMIC_CACHE_DIR = originalOverride;
    vi.restoreAllMocks();
  });

  it('reports non-success and malformed artifact responses', async () => {
    globalThis.fetch = vi.fn(async () => new Response('unavailable', { status: 502 })) as typeof fetch;
    await expect(fetchStrictArtifactsFromUrl('https://example.test/artifacts')).rejects.toThrow(
      'Unable to fetch strict artifact: 502',
    );

    globalThis.fetch = vi.fn(async () => ({
      ok: true,
      status: 200,
      headers: new Headers(),
      json: async () => {
        throw new SyntaxError('invalid');
      },
    })) as unknown as typeof fetch;
    await expect(fetchStrictArtifactsFromUrl('https://example.test/artifacts')).rejects.toThrow(
      'Unable to parse strict artifact payload',
    );
  });

  it('refuses a remote http artifact URL before fetching it', async () => {
    globalThis.fetch = vi.fn(async () => new Response('{}', { status: 200 })) as typeof fetch;
    await expect(loadStrictArtifactsFromUrl('http://example.test/artifacts')).rejects.toThrow(
      'artifact URL must use https: or a loopback http: host',
    );
    await expect(loadStrictArtifactsFromUrl('ftp://example.test/artifacts')).rejects.toThrow(
      'artifact URL must use https: or a loopback http: host',
    );
    expect(globalThis.fetch).not.toHaveBeenCalled();
  });

  it('accepts a loopback http artifact URL', async () => {
    for (const url of [
      'http://127.0.0.1:8000/_stackemic/artifacts',
      'http://localhost:8000/_stackemic/artifacts',
      'http://[::1]:8000/_stackemic/artifacts',
    ]) {
      globalThis.fetch = vi.fn(async () => new Response(JSON.stringify(makeStrictArtifact()), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })) as typeof fetch;
      await expect(loadStrictArtifactsFromUrl(url)).resolves.toMatchObject({ base_url: expect.any(String) });
      expect(globalThis.fetch).toHaveBeenCalledWith(url, expect.any(Object));
    }
  });

  it('refuses an artifact body whose SHA-256 digest does not match', async () => {
    const body = JSON.stringify(makeStrictArtifact());
    const digest = createHash('sha256').update(body).digest('hex');
    const serve = () => vi.fn(async () => new Response(body, { status: 200 })) as typeof fetch;

    globalThis.fetch = serve();
    await expect(
      loadStrictArtifactsFromUrl('https://example.test/artifacts', { expectedSha256: '0'.repeat(64) }),
    ).rejects.toThrow('artifact SHA-256 digest does not match the expected digest');

    globalThis.fetch = serve();
    await expect(
      loadStrictArtifactsFromUrl('https://example.test/artifacts', { expectedSha256: digest }),
    ).resolves.toMatchObject({ base_url: expect.any(String) });

    globalThis.fetch = serve();
    await expect(
      loadStrictArtifactsV3({
        endpoint: 'https://example.test/artifacts',
        expectedSha256: '0'.repeat(64),
      }),
    ).rejects.toThrow('artifact SHA-256 digest does not match the expected digest');
  });

  it('auto-syncs an explicit artifact file when all guards allow it', async () => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-auto-sync-'));
    const artifactsFile = path.join(root, 'artifacts.json');
    const outputDir = path.join(root, 'generated');
    await fs.writeFile(artifactsFile, JSON.stringify(makeStrictArtifact()));

    await ensureGeneratedClient({ outputDir, artifactsFile });
    await expect(fs.stat(path.join(outputDir, 'stackemic.artifacts.json'))).resolves.toBeTruthy();
  });

  it('auto-syncs from the runtime URL when no file is configured', async () => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-auto-sync-url-'));
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify(makeStrictArtifact()), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })) as typeof fetch;

    await ensureGeneratedClient({
      outputDir: path.join(root, 'generated'),
      artifactUrl: 'https://example.test/artifacts',
    });
    expect(globalThis.fetch).toHaveBeenCalledWith(
      'https://example.test/artifacts',
      expect.any(Object),
    );
  });

  it('loads nothing without a clients index and handles blank or absent projects', async () => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-project-cache-'));
    process.env.STACKEMIC_CACHE_DIR = root;
    expect(await loadArtifactsForProjectKey(' ')).toBeNull();

    const directDir = path.join(root, 'projects', 'direct');
    await fs.mkdir(directDir, { recursive: true });
    await fs.writeFile(
      path.join(directDir, 'stackemic.artifacts.json'),
      JSON.stringify(makeStrictArtifact({ base_url: '/direct' })),
    );
    await expect(loadArtifactsForProjectKey('direct')).resolves.toBeNull();

    const metadataDir = path.join(root, 'projects', 'metadata-only');
    await fs.mkdir(metadataDir, { recursive: true });
    await fs.writeFile(path.join(metadataDir, 'meta.json'), JSON.stringify({
      project_key: 'metadata-key',
      artifacts: {},
    }));
    await expect(loadArtifactsForProjectKey('metadata-key')).resolves.toBeNull();
    await expect(loadArtifactsForProjectKey('missing')).resolves.toBeNull();
  });
});
