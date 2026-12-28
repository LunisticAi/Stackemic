import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => {
  const originalClose = vi.fn(async () => undefined);
  const watcher = {
    on: vi.fn(),
    close: originalClose,
  };
  return {
    originalClose,
    watcher,
    watch: vi.fn(() => watcher),
    sync: vi.fn(async () => undefined),
    fetchArtifacts: vi.fn(),
    eventHandler: undefined as undefined | (() => void),
  };
});

vi.mock('chokidar', () => ({
  default: { watch: mocks.watch },
}));
vi.mock('../src/sync.js', () => ({ sync: mocks.sync }));
vi.mock('../src/artifacts.js', () => ({
  fetchStrictArtifactsFromUrl: mocks.fetchArtifacts,
}));

import { watchStackemicClient } from '../src/watch.js';

describe('watch production branches', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    mocks.sync.mockReset();
    mocks.sync.mockResolvedValue(undefined);
    mocks.fetchArtifacts.mockReset();
    mocks.watch.mockClear();
    mocks.originalClose.mockClear();
    mocks.watcher.close = mocks.originalClose;
    mocks.watcher.on.mockReset();
    mocks.watcher.on.mockImplementation((_event: string, handler: () => void) => {
      mocks.eventHandler = handler;
      return mocks.watcher;
    });
    mocks.eventHandler = undefined;
    vi.restoreAllMocks();
  });

  it('runs local sync immediately, coalesces file events, and reports failures', async () => {
    const onError = vi.fn();
    mocks.sync.mockRejectedValueOnce('initial failure').mockResolvedValue(undefined);
    const watcher = watchStackemicClient({
      artifactsFile: './artifacts.json',
      outDir: './generated',
    }, onError);
    await Promise.resolve();
    await Promise.resolve();
    expect(onError).toHaveBeenCalledWith(expect.objectContaining({ message: 'initial failure' }));

    mocks.eventHandler?.();
    mocks.eventHandler?.();
    await vi.advanceTimersByTimeAsync(200);
    expect(mocks.sync).toHaveBeenCalledTimes(2);
    await watcher.close();
  });

  it('logs local failures when no callback is provided', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    mocks.sync.mockRejectedValueOnce(new Error('local failure'));
    watchStackemicClient({ artifactsFile: './artifacts.json', outDir: './generated' });
    await Promise.resolve();
    await Promise.resolve();
    expect(error).toHaveBeenCalledWith('[stackemic-client] sync failed:', 'local failure');
  });

  it('reports remote errors, synchronizes changed artifacts, and cancels polling on close', async () => {
    const onError = vi.fn();
    mocks.fetchArtifacts
      .mockRejectedValueOnce('remote failure')
      .mockResolvedValueOnce({ status: 200, etag: '"v2"', artifacts: { version: 3 } })
      .mockResolvedValueOnce({ status: 304, etag: null, artifacts: null });
    const watcher = watchStackemicClient({ artifactUrl: 'https://example.test/artifacts' }, onError);
    await Promise.resolve();
    await Promise.resolve();
    expect(onError).toHaveBeenCalledWith(expect.objectContaining({ message: 'remote failure' }));

    await vi.advanceTimersByTimeAsync(2000);
    expect(mocks.sync).toHaveBeenCalledWith(
      expect.any(Object),
      { artifacts: { version: 3 } },
    );
    await vi.advanceTimersByTimeAsync(2000);
    await watcher.close();
    expect(mocks.originalClose).toHaveBeenCalledOnce();
  });
});
