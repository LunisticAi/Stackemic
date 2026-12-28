import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import http from 'node:http';
import type { AddressInfo } from 'node:net';

import { createStackemicClient } from '../src/bundle.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';
import { StackemicHttpError, StackemicAbortError } from '../src/runtime.js';
import type { StackemicClientArtifacts } from '../src/types.js';

let server: http.Server;
let baseUrl = '';

beforeAll(async () => {
  server = http.createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://localhost');
    if (url.pathname === '/status204') {
      res.statusCode = 204;
      return res.end();
    }
    if (url.pathname === '/slow') {
      setTimeout(() => {
        res.setHeader('content-type', 'text/plain');
        res.end('ok');
      }, 300);
      return;
    }
    if (url.pathname === '/echo') {
      let body = '';
      req.on('data', (chunk) => (body += chunk));
      req.on('end', () => {
        res.setHeader('content-type', 'application/json');
        res.end(
          JSON.stringify({
            method: req.method,
            headers: req.headers,
            url: req.url,
            body,
          })
        );
      });
      return;
    }
    res.statusCode = 404;
    res.end('not found');
  });
  await new Promise<void>((resolve) => server.listen(0, resolve));
  const address = server.address() as AddressInfo;
  baseUrl = `http://127.0.0.1:${address.port}`;
});

afterAll(async () => {
  await new Promise<void>((resolve) => server.close(() => resolve()));
});

function makeArtifacts(): StackemicClientArtifacts {
  return makeStrictArtifact({
    endpoints: {
      'Test.noContent': {
        id: 'Test.noContent',
        method: 'GET',
        path: '/status204',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        success_status: '204',
        options: {},
        error_contract: {},
        related_methods: [],
      },
      'Test.echo': {
        id: 'Test.echo',
        method: 'POST',
        path: '/echo',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: true,
        request_schema: { type: 'object' },
        response_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
      'Test.slow': {
        id: 'Test.slow',
        method: 'GET',
        path: '/slow',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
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
    stacks: {
      'demo:Test': {
        export_name: 'TestStack',
        model_name: 'Test',
        module: 'demo',
        methods: {
          noContent: {
            endpoint_id: 'Test.noContent',
            http_method: 'GET',
            path: '/status204',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          echo: {
            endpoint_id: 'Test.echo',
            http_method: 'POST',
            path: '/echo',
            path_params: [],
            query_params: [],
            has_body: true,
          },
          slow: {
            endpoint_id: 'Test.slow',
            http_method: 'GET',
            path: '/slow',
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: {
      TestStack: 'demo:Test',
    },
    models: {
      'demo:Test': {
        module: 'demo',
        name: 'Test',
      },
    },
    schemas: {},
  });
}

describe('network behavior against a real HTTP server', () => {
  it('returns undefined on 204 responses', async () => {
    const bundle = makeArtifacts();
    const stackemic = createStackemicClient(bundle, { baseUrl });
    const out = await stackemic.client.request('Test.noContent');
    expect(out).toBeUndefined();
  });

  it('rejects GET bodies unless explicitly enabled', async () => {
    const bundle = makeArtifacts();
    const stackemic = createStackemicClient(bundle, { baseUrl });
    await expect(
      stackemic.client.request('Test.noContent', { body: { ignored: true } } as any),
    ).rejects.toThrow('GET endpoint Test.noContent does not accept a request body');
  });

  it('sends default headers and JSON content-type with body', async () => {
    const bundle = makeArtifacts();
    const stackemic = createStackemicClient(bundle, {
      baseUrl,
      defaultHeaders: { 'X-Foo': 'Bar' },
    });
    const out = (await stackemic.client.request('Test.echo', { body: { x: 1 } })) as any;
    expect(out.method).toBe('POST');
    expect(out.headers['x-foo']).toBe('Bar');
    expect(out.headers['content-type']).toMatch(/application\/json/);
    expect(out.body).toContain('x');
  });

  it('allows overriding content-type via init headers', async () => {
    const bundle = makeArtifacts();
    const stackemic = createStackemicClient(bundle, { baseUrl });
    const out = (await stackemic.client.request('Test.echo', {
      headers: { 'Content-Type': 'application/custom' },
      body: { y: 2 },
    })) as any;
    expect(out.headers['content-type']).toBe('application/custom');
  });

  it('passes through BodyInit without forcing JSON', async () => {
    const bundle = makeArtifacts();
    const stackemic = createStackemicClient(bundle, { baseUrl });
    const fd = new FormData();
    fd.append('file', new Blob(['abc'], { type: 'text/plain' }), 'file.txt');
    const out = (await stackemic.client.request('Test.echo', { body: fd })) as any;
    expect(out.headers['content-type']).toMatch(/multipart\/form-data/i);
    expect(out.body).toContain('abc');
  });

  it('throws typed http error and supports onError interceptor', async () => {
    const bundle = makeArtifacts();
    const failing: StackemicClientArtifacts = {
      ...bundle,
      endpoints: {
        ...bundle.endpoints,
        'Test.fail': {
          ...bundle.endpoints['Test.noContent'],
          id: 'Test.fail',
          method: 'GET',
          path: '/fail',
          success_status: '400',
          error_contract: {
            '404': {
              description: 'not found',
            },
          },
        },
      },
    };
    const stackemic = createStackemicClient(failing, {
      baseUrl,
      retry: { attempts: 1, statuses: [] },
      interceptors: {
        onError: ({ error }) => {
          void error;
        },
      },
    });
    await expect(stackemic.client.request('Test.fail')).rejects.toBeInstanceOf(StackemicHttpError);
  });

  it('supports per-call timeout and throws abort error', async () => {
    const bundle = makeArtifacts();
    const stackemic = createStackemicClient(bundle, { baseUrl });
    await expect(stackemic.client.request('Test.slow', { timeoutMs: 10 })).rejects.toBeInstanceOf(StackemicAbortError);
  });
});
