import { describe, expect, it, beforeEach } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { StackemicHttpError, StackemicNetworkError } from '../src/runtime.js';
import { StackemicTanstack } from '@lunisticai/stackemic-tanstack';
import { makeStrictArtifact } from './helpers/strict-fixture.js';
import type { StackemicClientArtifacts } from '../src/types.js';

function makeArtifacts(): StackemicClientArtifacts {
  return makeStrictArtifact({
    endpoints: {
      'User.by_id': {
        id: 'User.by_id',
        method: 'GET',
        path: '/users/{user_id}',
        summary: null,
        description: null,
        tags: [],
        path_params: ['user_id'],
        query_params: ['verbose'],
        request_required: false,
        request_schema: null,
        response_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
      'Item.create': {
        id: 'Item.create',
        method: 'POST',
        path: '/items',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: true,
        request_schema: { type: 'object' },
        response_schema: null,
        success_status: '201',
        options: {},
        error_contract: {},
        related_methods: [],
      },
      'Item.bulk_create': {
        id: 'Item.bulk_create',
        method: 'POST',
        path: '/items/bulk_create',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: true,
        request_schema: {
          type: 'object',
          properties: {
            name: { type: 'array', items: { type: 'string' } },
          },
          required: ['name'],
        },
        response_schema: null,
        success_status: '201',
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'demo:User': {
        export_name: 'UserStack',
        model_name: 'User',
        module: 'demo',
        model_ids: ['demo:User', 'demo:Item'],
        methods: {
          by_id: {
            endpoint_id: 'User.by_id',
            http_method: 'GET',
            path: '/users/{user_id}',
            path_params: ['user_id'],
            query_params: ['verbose'],
            has_body: false,
          },
        },
      },
      'demo:Item': {
        export_name: 'ItemStack',
        model_name: 'Item',
        module: 'demo',
        methods: {
          create: {
            endpoint_id: 'Item.create',
            http_method: 'POST',
            path: '/items',
            path_params: [],
            query_params: [],
            has_body: true,
          },
          bulk_create: {
            endpoint_id: 'Item.bulk_create',
            http_method: 'POST',
            path: '/items/bulk_create',
            path_params: [],
            query_params: [],
            has_body: true,
          },
        },
      },
    },
    exports: {
      UserStack: 'demo:User',
      ItemStack: 'demo:Item',
    },
    models: {
      'demo:User': {
        module: 'demo',
        name: 'User',
        table_name: 'users',
        kind: 'primary',
        namespaces: {
          items: 'demo:Item',
        },
      },
      'demo:Item': {
        module: 'demo',
        name: 'Item',
        table_name: 'items',
        kind: 'companion',
        constellation_name: 'Item',
      },
    },
    schemas: {},
  });
}

function makeAuthoredStackArtifacts(): StackemicClientArtifacts {
  const base = makeArtifacts();
  return {
    ...base,
    stacks: {
      'demo:Users': {
        ...base.stacks['demo:User'],
        export_name: 'UsersStack',
        model_name: 'Users',
        primary_model_id: 'demo:User',
        model_ids: ['demo:User', 'demo:Item'],
      },
      'demo:Item': base.stacks['demo:Item'],
    },
    exports: { UsersStack: 'demo:Users', ItemStack: 'demo:Item' },
    models: {
      ...base.models,
      'demo:Users': { module: 'demo', name: 'Users', table_name: 'users', kind: 'stack' },
    },
  } as StackemicClientArtifacts;
}

describe('runtime client', () => {
  let artifacts = makeArtifacts();
  beforeEach(() => {
    artifacts = makeArtifacts();
  });

  it('attaches primary model namespaces to the authored stack that composes them', () => {
    const stackemic = createStackemicClient(makeAuthoredStackArtifacts(), {
      fetchImpl: (async () => new Response('{}')) as any,
    });
    const usersStack: any = stackemic.UsersStack;

    expect(typeof usersStack.by_id).toBe('function');
    expect(typeof usersStack.items?.create).toBe('function');
    expect(typeof usersStack.items_create).toBe('function');
  });

  it('attaches namespaces only for models that the stack composes', () => {
    const artifacts = makeArtifacts();
    artifacts.stacks['demo:User'].model_ids = ['demo:User'];
    const stackemic = createStackemicClient(artifacts, {
      fetchImpl: (async () => new Response('{}')) as any,
    });

    expect((stackemic.UserStack as any).items).toBeUndefined();
  });

  it('performs GET with path and query', async () => {
    const bundle = artifacts;
    const calls: Array<{ url: string; init: RequestInit }> = [];
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      calls.push({ url: String(url), init: init ?? {} });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;

    const stackemic = createStackemicClient(bundle, {
      plugins: [StackemicTanstack],
      fetchImpl,
    });
    const result = await stackemic.client.request('User.by_id', {
      pathParams: { user_id: 'abc' },
      query: { verbose: true },
    });
    expect((result as any).ok).toBe(true);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe('/api/users/abc?verbose=true');
    expect(calls[0].init?.method).toBe('GET');
  });

  it('performs POST with JSON body and content-type', async () => {
    const bundle = artifacts;
    let captured: { url: string; init: RequestInit } | null = null;
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      captured = { url: String(url), init: init ?? {} };
      return new Response(JSON.stringify({ id: 1 }), {
        status: 201,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;
    const stackemic = createStackemicClient(bundle, { fetchImpl });

    const out = await stackemic.ItemStack.create({ name: 'Widget' });
    expect((out as any).id).toBe(1);
    expect(captured?.url).toBe('/api/items');
    expect(captured?.init.method).toBe('POST');
    expect(captured?.init.headers && (captured?.init.headers as any)['Content-Type']).toBe('application/json');
    expect(typeof captured?.init.body).toBe('string');
    expect(String(captured?.init.body)).toContain('Widget');
  });

  it('accepts array-of-objects shorthand for bulk methods', async () => {
    const bundle = artifacts;
    let captured: { url: string; init: RequestInit } | null = null;
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      captured = { url: String(url), init: init ?? {} };
      return new Response(JSON.stringify([{ id: 1 }, { id: 2 }]), {
        status: 201,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;
    const stackemic = createStackemicClient(bundle, { fetchImpl });

    const out = await stackemic.ItemStack.bulk_create([
      { name: 'A' },
      { name: 'B' }
    ]);
    expect(Array.isArray(out)).toBe(true);
    expect(captured?.url).toBe('/api/items/bulk_create');
    expect(captured?.init.method).toBe('POST');
    expect(typeof captured?.init.body).toBe('string');
    expect(JSON.parse(String(captured?.init.body))).toEqual([
      { name: 'A' },
      { name: 'B' }
    ]);
  });

  it('mirrors Python stack tree on primary exports (hierarchical + flat aliases)', async () => {
    const bundle = artifacts;
    const calls: Array<{ url: string; init: RequestInit }> = [];
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      calls.push({ url: String(url), init: init ?? {} });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' }
      }) as Response;
    }) as any;

    const stackemic = createStackemicClient(bundle, { fetchImpl });
    const userStack: any = stackemic.UserStack;

    expect(typeof userStack.by_id).toBe('function');
    expect(typeof userStack.items?.create).toBe('function');
    expect(typeof userStack.item_create).toBe('function');
    expect(typeof userStack.items_create).toBe('function');

    await userStack.by_id({ user_id: 'u-1', verbose: true });
    await userStack.items.create({ name: 'Widget' });
    await userStack.item_create({ name: 'Widget 2' });
    await userStack.items_create({ name: 'Widget 3' });

    expect(calls).toHaveLength(4);
    expect(calls[0].url).toBe('/api/users/u-1?verbose=true');
    expect(calls[1].url).toBe('/api/items');
    expect(calls[2].url).toBe('/api/items');
    expect(calls[3].url).toBe('/api/items');
  });

  it('exposes TanStack queryOptions and mutationOptions', async () => {
    const bundle = artifacts;
    const calls: Array<{ url: string; init: RequestInit }> = [];
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      calls.push({ url: String(url), init: init ?? {} });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;
    const stackemic = createStackemicClient(bundle, {
      plugins: [StackemicTanstack],
      fetchImpl,
    });
    const { queryOptions, mutationOptions } = stackemic.plugin!;
    const q = queryOptions('User.by_id', { pathParams: { user_id: 1 } });
    expect(q.queryKey[0]).toBe('stackemic');
    const res = await q.queryFn();
    expect((res as any).ok).toBe(true);
    const m = mutationOptions('Item.create');
    const mres = await m.mutationFn?.({ init: { body: { name: 'X' } } } as any);
    expect((mres as any).ok ?? (mres as any).id !== undefined).toBeTruthy();
  });

  it('accepts TanStack as a client plugin', async () => {
    const bundle = artifacts;
    const fetchImpl: typeof fetch = (async () => {
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;
    const stackemic = createStackemicClient(bundle, {
      plugins: [StackemicTanstack],
      fetchImpl,
    });

    expect(stackemic.plugin?.helpers).toBeDefined();
    expect(typeof stackemic.queryOptions).toBe('function');
    expect(typeof stackemic.mutationOptions).toBe('function');
    expect(typeof stackemic.prefetch).toBe('function');
    expect(stackemic.queryOptions('User.by_id', { pathParams: { user_id: 1 } }).queryKey[0]).toBe('stackemic');
  });

  it('surfaces resolve() and endpoints()', () => {
    const bundle = artifacts;
    const stackemic = createStackemicClient(bundle);
    const spec = stackemic.client.resolve('User.by_id');
    expect(spec.method).toBe('GET');
    expect(Array.isArray(stackemic.client.endpoints)).toBe(true);
    expect(stackemic.client.endpoints.length).toBeGreaterThan(0);
  });

  it('surfaces onError with the effective URL after beforeRequest mutation', async () => {
    const bundle = artifacts;
    const seen: string[] = [];
    const fetchImpl: typeof fetch = (async () => {
      throw new Error('boom');
    }) as any;
    const stackemic = createStackemicClient(bundle, {
      fetchImpl,
      retry: { attempts: 1, statuses: [] },
      interceptors: {
        beforeRequest: () => ({ pathParams: { user_id: 'xyz' } }),
        onError: ({ url }) => {
          seen.push(url);
        }
      }
    });
    await expect(stackemic.client.request('User.by_id')).rejects.toBeInstanceOf(StackemicNetworkError);
    expect(seen).not.toHaveLength(0);
    expect(seen[0] ?? '').toContain('/users/xyz');
  });

  it('exposes structured endpoint errors and request id', async () => {
    const fetchImpl: typeof fetch = (async () => new Response(JSON.stringify({
      detail: { code: 'request_validation_failed', message: 'Invalid email', details: {
        errors: [{ code: 'invalid', message: 'Enter email', field: 'email' }],
      } },
    }), { status: 422, headers: { 'X-Request-ID': 'req-123' } })) as any;
    const stackemic = createStackemicClient(artifacts, { fetchImpl });
    try {
      await stackemic.client.request('User.by_id', { pathParams: { user_id: 'bad' } });
      throw new Error('expected request failure');
    } catch (error) {
      expect(error).toBeInstanceOf(StackemicHttpError);
      const failure = error as StackemicHttpError;
      expect(failure.code).toBe('request_validation_failed');
      expect(failure.serverMessage).toBe('Invalid email');
      expect(failure.fieldErrors).toEqual([{ code: 'invalid', message: 'Enter email', field: 'email' }]);
      expect(failure.requestId).toBe('req-123');
      expect(failure.retryable).toBe(false);
    }
  });

  it('exposes the retryable flag that the server sends', async () => {
    const fetchImpl: typeof fetch = (async () => new Response(JSON.stringify({
      detail: { code: 'database_busy', message: 'Database is busy', details: { retryable: true } },
    }), { status: 503 })) as any;
    const stackemic = createStackemicClient(artifacts, { fetchImpl });
    const failure = await stackemic.client.request('User.by_id', { pathParams: { user_id: 'busy' } })
      .then(() => { throw new Error('expected request failure'); }, (error: unknown) => error as StackemicHttpError);
    expect(failure).toBeInstanceOf(StackemicHttpError);
    expect(failure.code).toBe('database_busy');
    expect(failure.retryable).toBe(true);
  });

  it.each([
    ['https://api.example.com', 'https://api.example.com/api/users/7'],
    ['https://api.example.com/api', 'https://api.example.com/api/users/7'],
    ['https://api.example.com/api/', 'https://api.example.com/api/users/7'],
    ['https://api.example.com/v2', 'https://api.example.com/v2/api/users/7'],
  ])('builds the request URL for baseUrl %s', async (baseUrl, expected) => {
    const apiArtifacts = makeStrictArtifact({
      endpoints: {
        'User.by_id': {
          id: 'User.by_id',
          method: 'GET',
          path: '/api/users/{user_id}',
          summary: null,
          description: null,
          tags: [],
          path_params: ['user_id'],
          query_params: [],
          request_required: false,
          request_schema: null,
          response_schema: null,
          success_status: '200',
          options: {},
          error_contract: {},
          related_methods: [],
        },
      },
    });
    const seen: string[] = [];
    const fetchImpl: typeof fetch = (async (url: string | URL) => {
      seen.push(String(url));
      return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
    }) as any;
    const stackemic = createStackemicClient(apiArtifacts, { baseUrl, fetchImpl });
    await stackemic.client.request('User.by_id', { pathParams: { user_id: '7' } });
    expect(seen).toEqual([expected]);
  });

  it('exposes every key of the error details that the server sends', async () => {
    const fetchImpl: typeof fetch = (async () => new Response(JSON.stringify({
      detail: { code: 'revision_conflict', message: 'The project changed', details: {
        current_revision: 7,
        diagnostics: [{ code: 'stale' }],
      } },
    }), { status: 409 })) as any;
    const stackemic = createStackemicClient(artifacts, { fetchImpl });
    const failure = await stackemic.client.request('User.by_id', { pathParams: { user_id: 'stale' } })
      .then(() => { throw new Error('expected request failure'); }, (error: unknown) => error as StackemicHttpError);
    expect(failure).toBeInstanceOf(StackemicHttpError);
    expect(failure.details.current_revision).toBe(7);
    expect(failure.details).toEqual({ current_revision: 7, diagnostics: [{ code: 'stale' }] });
  });

  it.each([
    ['no details key', JSON.stringify({ detail: { code: 'not_found', message: 'Missing' } })],
    ['details that are not an object', JSON.stringify({ detail: { code: 'bad', details: ['x'] } })],
    ['a body that is not JSON', 'Service unavailable'],
  ])('gives empty details for %s', async (_label, body) => {
    const fetchImpl: typeof fetch = (async () => new Response(body, { status: 404 })) as any;
    const stackemic = createStackemicClient(artifacts, { fetchImpl });
    const failure = await stackemic.client.request('User.by_id', { pathParams: { user_id: 'gone' } })
      .then(() => { throw new Error('expected request failure'); }, (error: unknown) => error as StackemicHttpError);
    expect(failure.details).toEqual({});
    expect(Object.isFrozen(failure.details)).toBe(true);
  });

  it('throws rich errors on non-ok responses', async () => {
    const bundle = artifacts;
    const fetchImpl: typeof fetch = (async (url: string | URL) => {
      return new Response('nope', { status: 400 }) as Response;
    }) as any;
    const stackemic = createStackemicClient(bundle, { fetchImpl });
    await expect(
      stackemic.client.request('User.by_id', { pathParams: { user_id: 'bad' } })
    ).rejects.toThrow(/Stackemic request failed/);
  });
});
