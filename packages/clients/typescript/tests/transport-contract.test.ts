import { describe, expect, it } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

function makeArtifacts() {
  return makeStrictArtifact({
    endpoints: {
      'Search.search_run': {
        id: 'Search.search_run',
        method: 'POST',
        path: '/runs/{run_id}/search',
        summary: null,
        description: null,
        tags: [],
        path_params: ['run_id'],
        query_params: [],
        request_required: true,
        request_schema: {
          type: 'object',
          properties: {
            payload: {
              type: 'object',
              properties: {
                subjects: { type: 'array', items: { type: 'string' } },
                limit: { type: 'integer' },
              },
              required: ['subjects'],
            },
          },
          required: ['payload'],
        },
        response_schema: null,
        success_status: '201',
        options: {},
        error_contract: {},
        related_methods: [],
      },
      'Search.lookup': {
        id: 'Search.lookup',
        method: 'GET',
        path: '/runs/{run_id}/search',
        summary: null,
        description: null,
        tags: [],
        path_params: ['run_id'],
        query_params: ['payload'],
        query_param_schemas: {
          payload: {
            'x-stackemic-query-encoding': 'json',
            type: 'object',
            properties: { nested: { type: 'boolean' } },
            required: ['nested'],
          },
        },
        request_required: false,
        request_schema: null,
        response_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
      'Search.reserved_fields': {
        id: 'Search.reserved_fields',
        method: 'POST',
        path: '/reserved',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: true,
        request_schema: {
          type: 'object',
          properties: {
            body: { type: 'string' },
            query: { type: 'string' },
            pathParams: { type: 'string' },
            headers: { type: 'string' },
            method: { type: 'string' },
            signal: { type: 'string' },
            timeoutMs: { type: 'integer' },
          },
          required: ['body', 'query', 'pathParams', 'headers', 'method', 'signal', 'timeoutMs'],
          additionalProperties: false,
        },
        response_schema: null,
        success_status: '201',
        options: {},
        error_contract: {},
        related_methods: [],
      },
      'Search.reserved_locations': {
        id: 'Search.reserved_locations',
        method: 'GET',
        path: '/reserved/{pathParams}',
        summary: null,
        description: null,
        tags: [],
        path_params: ['pathParams'],
        query_params: ['query', 'body'],
        request_required: false,
        request_schema: null,
        response_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'demo:Search': {
        export_name: 'SearchStack',
        model_name: 'Search',
        module: 'demo',
        methods: {
          lookup: {
            endpoint_id: 'Search.lookup',
            http_method: 'GET',
            path: '/runs/{run_id}/search',
            path_params: ['run_id'],
            query_params: ['payload'],
            query_param_schemas: {
              payload: {
                'x-stackemic-query-encoding': 'json',
                type: 'object',
                properties: { nested: { type: 'boolean' } },
                required: ['nested'],
              },
            },
            has_body: false,
            request_required: false,
            request_schema: null,
          },
          search_run: {
            endpoint_id: 'Search.search_run',
            http_method: 'POST',
            path: '/runs/{run_id}/search',
            path_params: ['run_id'],
            query_params: [],
            has_body: true,
            request_required: true,
            request_schema: {
              type: 'object',
              properties: {
                payload: {
                  type: 'object',
                  properties: {
                    subjects: { type: 'array', items: { type: 'string' } },
                    limit: { type: 'integer' },
                  },
                  required: ['subjects'],
                },
              },
              required: ['payload'],
            },
          },
          reserved_fields: {
            endpoint_id: 'Search.reserved_fields',
            http_method: 'POST',
            path: '/reserved',
            path_params: [],
            query_params: [],
            has_body: true,
            request_required: true,
            request_schema: {
              type: 'object',
              properties: {
                body: { type: 'string' },
                query: { type: 'string' },
                pathParams: { type: 'string' },
                headers: { type: 'string' },
                method: { type: 'string' },
                signal: { type: 'string' },
                timeoutMs: { type: 'integer' },
              },
              required: ['body', 'query', 'pathParams', 'headers', 'method', 'signal', 'timeoutMs'],
              additionalProperties: false,
            },
          },
          reserved_locations: {
            endpoint_id: 'Search.reserved_locations',
            http_method: 'GET',
            path: '/reserved/{pathParams}',
            path_params: ['pathParams'],
            query_params: ['query', 'body'],
            has_body: false,
            request_required: false,
            request_schema: null,
          },
        },
      },
    },
    exports: {
      SearchStack: 'demo:Search',
    },
    models: {
      'demo:Search': {
        module: 'demo',
        name: 'Search',
        table_name: 'search',
        kind: 'primary',
        namespaces: {},
      },
    },
  });
}

describe('transport ownership contract', () => {
  it('sends structured path-scoped POST payloads only in the JSON body', async () => {
    let captured: { url: string; init: RequestInit } | null = null;
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      captured = { url: String(url), init: init ?? {} };
      return new Response(JSON.stringify({ ok: true }), {
        status: 201,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;
    const stackemic = createStackemicClient(makeArtifacts(), { fetchImpl });

    await (stackemic as any).SearchStack.search_run({
      run_id: 'run-1',
      payload: { subjects: ['Alice'], limit: 10 },
    });

    expect(captured?.url).toBe('/api/runs/run-1/search');
    expect(captured?.url).not.toContain('[object+Object]');
    expect(JSON.parse(String(captured?.init.body))).toEqual({
      payload: { subjects: ['Alice'], limit: 10 },
    });
  });

  it('serializes structured query values as JSON text', async () => {
    let capturedUrl = '';
    const fetchImpl = (async (url: string | URL) => {
      capturedUrl = String(url);
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }) as any;
    const stackemic = createStackemicClient(makeArtifacts(), { fetchImpl });

    await stackemic.SearchStack.lookup({
      run_id: 'run-1',
      payload: { nested: true },
    });

    const url = new URL(capturedUrl, 'http://stackemic.local');
    expect(url.searchParams.get('payload')).toBe('{"nested":true}');
  });

  it('keeps domain fields distinct from generated-method request options', async () => {
    let captured: { url: string; init: RequestInit } | null = null;
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      captured = { url: String(url), init: init ?? {} };
      return new Response(JSON.stringify({ ok: true }), {
        status: 201,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;
    const stackemic = createStackemicClient(makeArtifacts(), { fetchImpl });

    await stackemic.SearchStack.reserved_fields(
      {
        body: 'domain-body',
        query: 'domain-query',
        pathParams: 'domain-path-params',
        headers: 'domain-headers',
        method: 'domain-method',
        signal: 'domain-signal',
        timeoutMs: 77,
      },
      {
        headers: { authorization: 'Bearer token' },
        timeoutMs: 250,
      },
    );

    expect(captured?.url).toBe('/api/reserved');
    expect(JSON.parse(String(captured?.init.body))).toEqual({
      body: 'domain-body',
      query: 'domain-query',
      pathParams: 'domain-path-params',
      headers: 'domain-headers',
      method: 'domain-method',
      signal: 'domain-signal',
      timeoutMs: 77,
    });
    expect(captured?.init.method).toBe('POST');
    expect(captured?.init.headers).toMatchObject({
      authorization: 'Bearer token',
      'Content-Type': 'application/json',
    });
  });

  it('classifies path and query fields even when their names resemble envelopes', async () => {
    let captured: { url: string; init: RequestInit } | null = null;
    const fetchImpl: typeof fetch = (async (url: string | URL, init?: RequestInit) => {
      captured = { url: String(url), init: init ?? {} };
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }) as Response;
    }) as any;
    const stackemic = createStackemicClient(makeArtifacts(), { fetchImpl });

    await stackemic.SearchStack.reserved_locations({
      pathParams: 'literal-path',
      query: 'literal-query',
      body: 'literal-body',
    });

    expect(captured?.url).toBe(
      '/api/reserved/literal-path?query=literal-query&body=literal-body',
    );
    expect(captured?.init.body).toBeUndefined();
  });
});
