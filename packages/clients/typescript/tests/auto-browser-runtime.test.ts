import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  createArtifactsStackemicClient,
  loadStrictArtifactsV3,
} from '../src/auto-browser.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

describe('browser artifact loading', () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('builds encoded query URLs and applies secure request defaults', async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify(makeStrictArtifact()), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })) as typeof fetch;

    await loadStrictArtifactsV3({
      endpoint: '/artifacts?existing=1',
      query: { project: 'hello world', refresh: true, count: 2, skipped: null },
      fetchImpl,
      requestInit: { headers: { Accept: 'application/json' } },
    });

    expect(fetchImpl).toHaveBeenCalledWith(
      '/artifacts?existing=1&project=hello+world&refresh=true&count=2',
      expect.objectContaining({
        method: 'GET',
        credentials: 'omit',
        cache: 'no-store',
      }),
    );
  });

  it('refuses a remote http artifact URL before any fetch', async () => {
    const fetchImpl = vi.fn() as unknown as typeof fetch;

    await expect(loadStrictArtifactsV3({
      endpoint: 'http://example.com/_stackemic/artifacts',
      fetchImpl,
    })).rejects.toThrow('artifact URL must use https: or a loopback http: host');
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it('uses the default endpoint and creates a working client', async () => {
    const artifact = makeStrictArtifact();
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify(artifact), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })) as typeof fetch;

    const result = await createArtifactsStackemicClient({ fetchImpl });
    expect(result.client.endpoints).toEqual([]);
    expect(fetchImpl).toHaveBeenCalledWith('/stackemic/artifacts', expect.any(Object));
  });

  it('reports HTTP, JSON, strict-contract, and missing-fetch failures', async () => {
    await expect(loadStrictArtifactsV3({
      fetchImpl: vi.fn(async () => new Response('no', { status: 503 })) as typeof fetch,
    })).rejects.toThrow('Failed to load Stackemic artifacts: 503');

    await expect(loadStrictArtifactsV3({
      fetchImpl: vi.fn(async () => ({
        ok: true,
        json: async () => {
          throw new SyntaxError('bad');
        },
      })) as unknown as typeof fetch,
    })).rejects.toThrow('Invalid JSON payload');

    await expect(loadStrictArtifactsV3({
      fetchImpl: vi.fn(async () => new Response(JSON.stringify({ version: 1 }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })) as typeof fetch,
    })).rejects.toThrow('Unsupported artifact version');

    globalThis.fetch = undefined as unknown as typeof fetch;
    await expect(loadStrictArtifactsV3()).rejects.toThrow('A fetch implementation is required');
  });
});
