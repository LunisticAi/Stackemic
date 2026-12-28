import { readFileSync } from 'node:fs';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  sync: vi.fn(async () => undefined),
  watch: vi.fn(),
}));

vi.mock('../src/sync.js', () => ({ sync: mocks.sync }));
vi.mock('../src/watch.js', () => ({ watchStackemicClient: mocks.watch }));

import { main } from '../src/cli.js';

describe('CLI command and option contracts', () => {
  beforeEach(() => {
    mocks.sync.mockClear();
    mocks.watch.mockClear();
    vi.restoreAllMocks();
  });

  it('prints help and package version', async () => {
    const log = vi.spyOn(console, 'log').mockImplementation(() => undefined);
    await expect(main(['--help'])).resolves.toBe(0);
    expect(log).toHaveBeenCalledWith(expect.stringContaining('Usage: stackemic-client'));

    log.mockClear();
    await expect(main(['--version'])).resolves.toBe(0);
    const metadata = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
    expect(log).toHaveBeenCalledWith(metadata.version);
  });

  it('parses every source option for sync and eject', async () => {
    await expect(main([
      'sync',
      '--out', 'generated',
      '--project', 'project-key',
      '--artifact-url', 'https://example.test/artifacts',
      '--artifacts-file', 'fixtures/artifacts.json',
    ])).resolves.toBe(0);
    expect(mocks.sync).toHaveBeenCalledWith(
      expect.objectContaining({
        projectKey: 'project-key',
        artifactUrl: 'https://example.test/artifacts',
      }),
      { mode: 'sync' },
    );

    await expect(main(['eject'])).resolves.toBe(0);
    expect(mocks.sync).toHaveBeenLastCalledWith(expect.any(Object), { mode: 'eject' });
  });

  it('passes --client with --project and with --artifact-url', async () => {
    await expect(main(['sync', '--project', 'demo', '--client', 'browser'])).resolves.toBe(0);
    expect(mocks.sync).toHaveBeenLastCalledWith(
      expect.objectContaining({ projectKey: 'demo', client: 'browser' }),
      { mode: 'sync' },
    );

    await expect(
      main(['sync', '--artifact-url', 'https://example.test/artifacts', '--client', 'browser']),
    ).resolves.toBe(0);
    expect(mocks.sync).toHaveBeenLastCalledWith(
      expect.objectContaining({ artifactUrl: 'https://example.test/artifacts', client: 'browser' }),
      { mode: 'sync' },
    );
  });

  it('rejects --client with only --artifacts-file', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    mocks.sync.mockClear();

    await expect(
      main(['sync', '--artifacts-file', 'fixtures/artifacts.json', '--client', 'browser']),
    ).resolves.toBe(1);

    expect(error).toHaveBeenCalledWith(
      '[stackemic-client]',
      '--client needs --project or --artifact-url',
    );
    expect(mocks.sync).not.toHaveBeenCalled();
  });

  it('starts watch mode for dev and explicit watch', async () => {
    await expect(main(['dev'])).resolves.toBe(0);
    await expect(main(['sync', '--watch'])).resolves.toBe(0);
    expect(mocks.watch).toHaveBeenNthCalledWith(1, expect.objectContaining({ watch: true }));
    expect(mocks.watch).toHaveBeenNthCalledWith(2, expect.objectContaining({ watch: true }));
  });

  it('returns a failure code for unknown options, commands, and sync errors', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    await expect(main(['--unknown'])).resolves.toBe(1);
    await expect(main(['unknown-command'])).resolves.toBe(1);
    mocks.sync.mockRejectedValueOnce(new Error('generation failed'));
    await expect(main(['sync'])).resolves.toBe(1);
    expect(error).toHaveBeenCalledWith('[stackemic-client]', expect.any(String));
  });
});
