import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import {
  createClientFactory,
  StackemicAbortError,
  StackemicHttpError,
  StackemicNetworkError,
  StackemicStartupFailedError,
  StackemicStartupTimeoutError,
} from '../src/runtime.js';
import type { StackemicConnectionState } from '../src/runtime.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

const map = {
  list: {
    id: 'list',
    method: 'GET',
    path: '/api/items',
    pathParams: [],
    queryParams: [],
    hasBody: false,
    responseTransport: 'json',
  },
  create: {
    id: 'create',
    method: 'POST',
    path: '/api/items',
    pathParams: [],
    queryParams: [],
    hasBody: true,
    responseTransport: 'json',
  },
} as const;

const factory = createClientFactory(map as any);

function notReady(code = 'runtime_not_ready', retryAfter: string | null = '1'): Response {
  const headers: Record<string, string> = { 'content-type': 'application/json' };
  if (retryAfter !== null) headers['retry-after'] = retryAfter;
  return new Response(JSON.stringify({ detail: { code, message: 'Runtime startup incomplete.' } }), {
    status: 503,
    headers,
  });
}

function ok(body: unknown = []): Response {
  return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } });
}

function refused(): TypeError {
  return new TypeError('fetch failed', {
    cause: Object.assign(new Error('connect ECONNREFUSED 127.0.0.1:8000'), { code: 'ECONNREFUSED' }),
  });
}

describe('client startup policy', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('waits for Retry-After while the runtime answers runtime_not_ready, then returns the result', async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(notReady())
      .mockResolvedValueOnce(ok([{ id: 1 }]));
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });

    const pending = client.request('list' as any);
    await vi.advanceTimersByTimeAsync(999);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);

    await expect(pending).resolves.toEqual([{ id: 1 }]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it('sends a POST again only because the runtime did not run it', async () => {
    const fetchImpl = vi.fn()
      .mockRejectedValueOnce(refused())
      .mockResolvedValueOnce(notReady())
      .mockResolvedValueOnce(ok({ id: 7 }));
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });

    const pending = client.request('create' as any, { body: { name: 'a' } } as any);
    await vi.advanceTimersByTimeAsync(5_000);

    await expect(pending).resolves.toEqual({ id: 7 });
    expect(fetchImpl).toHaveBeenCalledTimes(3);
  });

  it('does not send a POST again after a network failure that may have reached the runtime', async () => {
    const fetchImpl = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });

    await expect(client.request('create' as any, { body: { name: 'a' } } as any)).rejects.toBeInstanceOf(
      StackemicNetworkError,
    );
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('waits on an opaque network failure for an idempotent method', async () => {
    const fetchImpl = vi.fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(ok());
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });

    const pending = client.request('list' as any);
    await vi.advanceTimersByTimeAsync(5_000);

    await expect(pending).resolves.toEqual([]);
  });

  it('does not wait on an error that is not a fetch network failure', async () => {
    const fetchImpl = vi.fn().mockRejectedValue(new Error('custom transport failed'));
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });

    await expect(client.request('list' as any)).rejects.toBeInstanceOf(StackemicNetworkError);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(client.connection.state).toBe('connecting');
  });

  it('fails with StackemicStartupTimeoutError when the runtime is not ready in time', async () => {
    const fetchImpl = vi.fn().mockImplementation(async () => notReady());
    const client = factory({
      baseUrl: 'http://127.0.0.1:8000',
      fetchImpl: fetchImpl as any,
      startup: { timeoutMs: 2_500 },
    });

    const pending = client.request('list' as any);
    const outcome = expect(pending).rejects.toMatchObject({
      name: 'StackemicStartupTimeoutError',
      code: 'runtime_not_ready',
      timeoutMs: 2_500,
    });
    await vi.advanceTimersByTimeAsync(3_000);
    await outcome;
    await expect(pending).rejects.toBeInstanceOf(StackemicStartupTimeoutError);
    await expect(pending).rejects.toThrow(
      'No ready Stackemic runtime at http://127.0.0.1:8000 after 2500 ms (runtime_not_ready). Start the backend, or increase startup.timeoutMs.',
    );
    expect(client.connection.state).toBe('failed');
  });

  it('fails at once with StackemicStartupFailedError when runtime startup failed', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(notReady('runtime_startup_failed'));
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });

    const error = await client.request('list' as any).catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(StackemicStartupFailedError);
    expect(error).toBeInstanceOf(StackemicHttpError);
    expect((error as StackemicStartupFailedError).code).toBe('runtime_startup_failed');
    expect((error as Error).message).toContain('Read the backend log');
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(client.connection.state).toBe('failed');
  });

  it('keeps a plain 503 without the startup code as an HTTP error', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response('busy', { status: 503 }));
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });

    await expect(client.request('list' as any)).rejects.toMatchObject({ name: 'StackemicHttpError', status: 503 });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('fails fast with startup: false', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(notReady());
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any, startup: false });

    await expect(client.request('list' as any)).rejects.toMatchObject({ code: 'runtime_not_ready', status: 503 });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('does not use retry attempts for startup waits', async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(notReady())
      .mockResolvedValueOnce(notReady())
      .mockResolvedValueOnce(notReady())
      .mockResolvedValueOnce(new Response('boom', { status: 500 }))
      .mockResolvedValueOnce(ok());
    const client = factory({
      baseUrl: 'http://127.0.0.1:8000',
      fetchImpl: fetchImpl as any,
      retry: { attempts: 2, statuses: [500], baseDelayMs: 1, maxDelayMs: 1 },
    });

    const pending = client.request('list' as any);
    await vi.advanceTimersByTimeAsync(5_000);

    await expect(pending).resolves.toEqual([]);
    expect(fetchImpl).toHaveBeenCalledTimes(5);
  });

  it('stops waiting when the caller aborts', async () => {
    const fetchImpl = vi.fn().mockImplementation(async () => notReady());
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });
    const controller = new AbortController();

    const pending = client.request('list' as any, { signal: controller.signal } as any);
    const outcome = expect(pending).rejects.toBeInstanceOf(StackemicAbortError);
    await vi.advanceTimersByTimeAsync(10);
    controller.abort();
    await vi.advanceTimersByTimeAsync(0);
    await outcome;
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('reports connecting, open, reconnecting and open again', async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(notReady())
      .mockResolvedValueOnce(ok())
      .mockRejectedValueOnce(refused())
      .mockResolvedValueOnce(new Response('missing', { status: 404 }));
    const client = factory({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchImpl as any });
    const states: StackemicConnectionState[] = [];
    const unsubscribe = client.connection.onStateChange((state) => states.push(state));
    expect(client.connection.state).toBe('connecting');

    const first = client.request('list' as any);
    await vi.advanceTimersByTimeAsync(1_000);
    await first;
    const second = client.request('list' as any).catch(() => undefined);
    await vi.advanceTimersByTimeAsync(5_000);
    await second;
    unsubscribe();

    expect(states).toEqual(['open', 'reconnecting', 'open']);
    expect(client.connection.state).toBe('open');
  });
});

describe('bundle connection', () => {
  it('exposes the root client connection on the bundle', () => {
    const bundle = createStackemicClient(makeStrictArtifact(), {
      fetchImpl: vi.fn() as any,
    }) as any;

    expect(bundle.connection).toBe(bundle.client.connection);
    expect(bundle.connection.state).toBe('connecting');
  });
});
