import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../src/artifacts.js', () => ({
  fetchStrictArtifactsFromUrl: vi.fn(),
}));

vi.mock('../src/sync.js', () => ({
  sync: vi.fn(() => Promise.resolve(true)),
}));

import { fetchStrictArtifactsFromUrl } from '../src/artifacts.js';
import { sync } from '../src/sync.js';
import { watchStackemicClient } from '../src/watch.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

async function flushTimers(): Promise<void> {
  await Promise.resolve();
  await vi.advanceTimersByTimeAsync(0);
}

describe('watch/sync contract', () => {
  afterEach(async () => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('does not call sync again when URL polling returns 304', async () => {
    vi.useFakeTimers();

    const fetchMock = vi.mocked(fetchStrictArtifactsFromUrl);
    const syncMock = vi.mocked(sync);
    fetchMock.mockResolvedValueOnce({
      status: 200,
      etag: '"v1"',
      lastModified: null,
      artifacts: makeStrictArtifact(),
    });
    fetchMock.mockResolvedValueOnce({
      status: 304,
      etag: '"v1"',
      lastModified: null,
      artifacts: null,
    });

    const watcher = watchStackemicClient({
      artifactUrl: 'http://stackemic.test/_stackemic/artifacts',
      outDir: '/tmp/stackemic-watch-sync-contract',
    });

    await flushTimers();
    expect(syncMock).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(2000);
    await flushTimers();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1]?.[1]?.headers).toEqual({ 'If-None-Match': '"v1"' });
    expect(syncMock).toHaveBeenCalledTimes(1);

    await watcher.close();
  });
});
