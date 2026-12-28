import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  createClientFactory,
  parseRateLimit,
  StackemicAbortError,
  StackemicHttpError,
  StackemicNetworkError,
} from '../src/runtime.js';

const map = {
  path: {
    id: 'path',
    method: 'GET',
    path: '/api/items/{item_id}',
    pathParams: ['item_id'],
    queryParams: ['active'],
    hasBody: false,
    responseTransport: 'json',
  },
  post: {
    id: 'post',
    method: 'POST',
    path: 'items',
    pathParams: [],
    queryParams: [],
    hasBody: true,
    responseTransport: 'json',
  },
  idempotentPost: {
    id: 'idempotentPost',
    method: 'POST',
    path: '/idempotent-items',
    pathParams: [],
    queryParams: [],
    hasBody: true,
    responseTransport: 'json',
    idempotency: {
      enabled: true,
      scope: 'application',
    },
  },
  empty: {
    id: 'empty',
    method: 'DELETE',
    path: '/empty',
    pathParams: [],
    queryParams: [],
    hasBody: false,
    responseTransport: 'json',
  },
  binary: {
    id: 'binary',
    method: 'GET',
    path: '/binary',
    pathParams: [],
    queryParams: [],
    hasBody: false,
    responseTransport: 'binary',
  },
  text: {
    id: 'text',
    method: 'GET',
    path: '/text',
    pathParams: [],
    queryParams: [],
    hasBody: false,
    responseTransport: 'text',
  },
  stream: {
    id: 'stream',
    method: 'GET',
    path: '/stream',
    pathParams: [],
    queryParams: [],
    hasBody: false,
    responseTransport: 'sse',
  },
} as const;

describe('runtime production branches', () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('validates fetch availability, endpoint IDs, parameters, and scalar queries', async () => {
    globalThis.fetch = undefined as unknown as typeof fetch;
    expect(() => createClientFactory(map)()).toThrow('A fetch implementation is required');
    globalThis.fetch = originalFetch;

    const client = createClientFactory(map)({
      baseUrl: '/api/',
      fetchImpl: vi.fn() as unknown as typeof fetch,
    });
    expect(() => client.resolve('missing' as never)).toThrow('Unknown Stackemic endpoint');
    await expect(client.request('missing' as never)).rejects.toThrow('Unknown Stackemic endpoint');
    expect(() => client.url('path')).toThrow('Missing path parameters');
    expect(() => client.url('path', { pathParams: {} } as never)).toThrow('Missing path parameter item_id');
    expect(() => client.url('path', {
      pathParams: { item_id: 'a/b' },
      query: { active: { invalid: true } },
    } as never)).toThrow('must be a scalar value');
    expect(client.url('path', {
      pathParams: { item_id: 'a/b' },
      query: { active: true, ignored: null },
    })).toBe('/api/items/a%2Fb?active=true');
    expect(client.url('post')).toBe('/api/items');
  });

  describe('list query parameters', () => {
    const listMap = {
      frames: {
        id: 'frames',
        method: 'GET',
        path: '/frames',
        pathParams: [],
        queryParams: ['ids', 'tags', 'filter', 'limit'],
        queryParamSchemas: {
          ids: { type: 'array', items: { type: 'integer' }, default: [] },
          tags: { anyOf: [{ type: 'array', items: { type: 'string' } }, { type: 'null' }] },
          filter: {
            type: 'array',
            items: { type: 'string' },
            'x-stackemic-query-encoding': 'json',
          },
        },
        hasBody: false,
        responseTransport: 'json',
      },
    } as const;
    const client = createClientFactory(listMap)({ fetchImpl: vi.fn() as unknown as typeof fetch });

    it.each([
      ['several items', { ids: [1, 2] }, '/frames?ids=1&ids=2'],
      ['one item', { ids: [3] }, '/frames?ids=3'],
      ['falsy items', { ids: [0], tags: ['', 'a'] }, '/frames?ids=0&tags=&tags=a'],
      ['a nullable list', { tags: ['a&b', 'c,d'] }, '/frames?tags=a%26b&tags=c%2Cd'],
      ['an empty list', { ids: [] }, '/frames'],
      ['an empty list and a scalar', { ids: [], limit: 5 }, '/frames?limit=5'],
      ['a list with the JSON marker', { filter: ['a', 'b'] }, '/frames?filter=%5B%22a%22%2C%22b%22%5D'],
    ])('encodes %s', (_name, query, expected) => {
      expect(client.url('frames', { query })).toBe(expected);
    });

    it.each([
      ['an object', [1, { a: 1 }]],
      ['a nested list', [[1, 2]]],
      ['null', [1, null]],
      ['undefined', [undefined]],
    ])('refuses %s as an item', (_name, ids) => {
      expect(() => client.url('frames', { query: { ids } } as never)).toThrow(
        'Query parameter ids for frames must contain only scalar items'
      );
    });
  });

  it('handles native request bodies and every unary response transport', async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(new Response(Uint8Array.from([1, 2, 3]), { status: 200 }))
      .mockResolvedValueOnce(new Response('plain', { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }));
    const client = createClientFactory(map)({ fetchImpl });

    await expect(client.request('empty')).resolves.toBeUndefined();
    await expect(client.request('binary')).resolves.toBeInstanceOf(ArrayBuffer);
    await expect(client.request('text')).resolves.toBe('plain');
    await expect(client.request('post', {
      body: new URLSearchParams({ name: 'native' }),
    })).resolves.toEqual({ ok: true });
    expect(fetchImpl.mock.calls[3][1]?.body).toBeInstanceOf(URLSearchParams);
  });

  it('retries configured HTTP and network failures and reports final errors', async () => {
    vi.spyOn(Math, 'random').mockReturnValue(0);
    const onError = vi.fn();
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response('retry', { status: 503 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }))
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ recovered: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }))
      .mockRejectedValueOnce('socket closed');
    const client = createClientFactory(map)({
      fetchImpl,
      retry: { attempts: 2, baseDelayMs: 0, maxDelayMs: 0 },
      interceptors: { onError },
    });

    await expect(client.request('text')).resolves.toBe('{"ok":true}');
    await expect(client.request('path', { pathParams: { item_id: '1' } })).resolves.toEqual({ recovered: true });
    await expect(client.request('binary')).rejects.toBeInstanceOf(StackemicNetworkError);
    expect(onError).toHaveBeenCalled();

    const noRetry = createClientFactory(map)({
      fetchImpl: vi.fn(async () => new Response('denied', { status: 503 })) as typeof fetch,
      retry: { attempts: 2, methods: ['POST'] },
    });
    await expect(noRetry.request('text')).rejects.toBeInstanceOf(StackemicHttpError);
  });

  it('never retries unsafe mutations without endpoint idempotency', async () => {
    const httpFetch = vi.fn()
      .mockResolvedValueOnce(new Response('committed then failed', { status: 503 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ duplicated: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }));
    const httpClient = createClientFactory(map)({
      fetchImpl: httpFetch,
      retry: { attempts: 2, methods: ['POST'], baseDelayMs: 0, maxDelayMs: 0 },
    });

    await expect(httpClient.request('post', { body: { value: 'one' } }))
      .rejects.toBeInstanceOf(StackemicHttpError);
    expect(httpFetch).toHaveBeenCalledOnce();

    const networkFetch = vi.fn()
      .mockRejectedValueOnce(new TypeError('connection lost after write'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ duplicated: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }));
    const networkClient = createClientFactory(map)({
      fetchImpl: networkFetch,
      retry: { attempts: 2, methods: ['POST'], baseDelayMs: 0, maxDelayMs: 0 },
    });

    await expect(networkClient.request('post', { body: { value: 'one' } }))
      .rejects.toBeInstanceOf(StackemicNetworkError);
    expect(networkFetch).toHaveBeenCalledOnce();
  });

  it('retries idempotent mutations with one stable generated key', async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response('retry', { status: 503 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }));
    const idempotencyKeyFactory = vi.fn(() => 'logical-request-1');
    const client = createClientFactory(map)({
      fetchImpl,
      idempotencyKeyFactory,
      retry: { attempts: 2, methods: ['POST'], baseDelayMs: 0, maxDelayMs: 0 },
    });

    await expect(client.request('idempotentPost', { body: { value: 'one' } }))
      .resolves.toEqual({ ok: true });
    expect(idempotencyKeyFactory).toHaveBeenCalledOnce();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(fetchImpl.mock.calls.map((call) => (call[1]?.headers as Record<string, string>)[
      'Idempotency-Key'
    ])).toEqual(['logical-request-1', 'logical-request-1']);
  });

  it('reuses an explicit idempotency key and does not call the key factory', async () => {
    const fetchImpl = vi.fn()
      .mockRejectedValueOnce(new TypeError('connection lost after write'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }));
    const idempotencyKeyFactory = vi.fn(() => 'generated-key');
    const client = createClientFactory(map)({
      fetchImpl,
      defaultHeaders: { 'Idempotency-Key': 'default-key' },
      idempotencyKeyFactory,
      retry: { attempts: 2, methods: ['POST'], baseDelayMs: 0, maxDelayMs: 0 },
    });

    await expect(client.request('idempotentPost', {
      body: { value: 'one' },
      headers: { 'idempotency-key': 'caller-key' },
    })).resolves.toEqual({ ok: true });
    expect(idempotencyKeyFactory).not.toHaveBeenCalled();
    expect(fetchImpl.mock.calls.map((call) => (call[1]?.headers as Record<string, string>)[
      'Idempotency-Key'
    ])).toEqual(['caller-key', 'caller-key']);
  });

  it('runs interceptors and preserves explicit transport defaults', async () => {
    const beforeRequest = vi.fn(async ({ init }) => ({
      ...init,
      headers: { 'X-Test': 'yes' },
      credentials: 'same-origin' as RequestCredentials,
      redirect: 'follow' as RequestRedirect,
      referrerPolicy: 'origin' as ReferrerPolicy,
    }));
    const afterResponse = vi.fn();
    const fetchImpl = vi.fn(async () => new Response('ok', { status: 200 })) as typeof fetch;
    const client = createClientFactory(map)({
      fetchImpl,
      defaultHeaders: { 'X-Default': 'yes' },
      interceptors: { beforeRequest, afterResponse },
    });

    await expect(client.request('text')).resolves.toBe('ok');
    expect(beforeRequest).toHaveBeenCalledOnce();
    expect(afterResponse).toHaveBeenCalledOnce();
    expect(fetchImpl).toHaveBeenCalledWith('/text', expect.objectContaining({
      credentials: 'same-origin',
      redirect: 'follow',
      referrerPolicy: 'origin',
    }));
  });

  it('maps timeout aborts and caller abort signals', async () => {
    const abortingFetch = vi.fn(async (_url: string | URL, init?: RequestInit) => (
      new Promise<Response>((_resolve, reject) => {
        if (init?.signal?.aborted) {
          reject(new DOMException('aborted', 'AbortError'));
          return;
        }
        init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
      })
    )) as typeof fetch;
    const onError = vi.fn();
    const client = createClientFactory(map)({
      fetchImpl: abortingFetch,
      timeoutMs: 1,
      interceptors: { onError },
    });
    await expect(client.request('text')).rejects.toBeInstanceOf(StackemicAbortError);
    expect(onError).toHaveBeenCalledOnce();

    const controller = new AbortController();
    controller.abort();
    await expect(client.request('text', { signal: controller.signal })).rejects.toBeInstanceOf(StackemicAbortError);
  });

  it('rejects malformed streaming responses', async () => {
    const wrongType = createClientFactory(map)({
      fetchImpl: vi.fn(async () => new Response('data', {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })) as typeof fetch,
    });
    await expect(wrongType.request('stream')).rejects.toThrow('requires a text/event-stream response');

    const noBody = createClientFactory(map)({
      fetchImpl: vi.fn(async () => ({
        ok: true,
        status: 200,
        headers: new Headers({ 'content-type': 'text/event-stream' }),
        body: null,
      })) as unknown as typeof fetch,
    });
    await expect(noBody.request('stream')).rejects.toThrow('returned no response body');
  });

  it('parses complete and absent rate limit headers', () => {
    const complete = new Response(null, {
      headers: {
        'x-ratelimit-limit': '10',
        'x-ratelimit-remaining': '4',
        'x-ratelimit-reset': '2',
      },
    });
    expect(parseRateLimit(complete)).toMatchObject({
      limit: 10,
      remaining: 4,
      resetSeconds: 2,
    });
    expect(parseRateLimit(complete).resetAt).toBeInstanceOf(Date);
    expect(parseRateLimit(new Response()).resetAt).toBeUndefined();
  });

  it('allows explicitly insecure browser URLs, forwards later aborts, and retries allowed methods', async () => {
    (globalThis as Record<string, unknown>).window = {
      location: { origin: 'https://app.example' },
    };
    const controller = new AbortController();
    const fetchImpl = vi.fn()
      .mockImplementationOnce(async (_url: string | URL, init?: RequestInit) => (
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener(
            'abort',
            () => reject(new DOMException('aborted', 'AbortError')),
          );
        })
      ))
      .mockResolvedValueOnce(new Response('retry', { status: 503 }))
      .mockResolvedValueOnce(new Response('ok', { status: 200 }));
    const client = createClientFactory(map)({
      baseUrl: 'http://example.test',
      allowInsecureHttp: true,
      fetchImpl,
      retry: { attempts: 2, methods: ['GET'], baseDelayMs: 0, maxDelayMs: 0 },
    });

    const pending = client.request('text', { signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toBeInstanceOf(StackemicAbortError);
    await expect(client.request('text')).resolves.toBe('ok');
    delete (globalThis as Record<string, unknown>).window;
  });
});
