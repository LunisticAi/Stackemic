import { describe, expect, it } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

function transportArtifacts() {
  const modelId = 'demo:Files';
  return makeStrictArtifact({
    endpoints: {
      'Files.text': {
        id: 'Files.text',
        method: 'GET',
        path: '/files/readme',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        response_transport: 'text',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Files.binary': {
        id: 'Files.binary',
        method: 'GET',
        path: '/files/archive',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: { type: 'string', format: 'binary' },
        response_transport: 'binary',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      [modelId]: {
        export_name: 'FilesStack',
        model_name: 'Files',
        module: 'demo',
        primary_model_id: modelId,
        model_ids: [modelId],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: ['Files.text', 'Files.binary'],
        methods: {
          text: {
            endpoint_id: 'Files.text',
            http_method: 'GET',
            path: '/files/readme',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          binary: {
            endpoint_id: 'Files.binary',
            http_method: 'GET',
            path: '/files/archive',
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: { FilesStack: modelId },
    models: { [modelId]: { module: 'demo', name: 'Files' } },
  });
}

describe('response transports', () => {
  it('returns text and binary bodies without JSON coercion', async () => {
    const client = createStackemicClient(transportArtifacts(), {
      fetchImpl: (async (input) => {
        if (String(input).endsWith('/readme')) {
          return new Response('hello', {
            headers: { 'content-type': 'text/plain' },
          });
        }
        return new Response(new Uint8Array([1, 2, 3]), {
          headers: { 'content-type': 'application/octet-stream' },
        });
      }) as typeof fetch,
    });

    await expect(client.FilesStack.text()).resolves.toBe('hello');
    const binary = await client.FilesStack.binary();
    expect(binary).toBeInstanceOf(ArrayBuffer);
    expect(Array.from(new Uint8Array(binary))).toEqual([1, 2, 3]);
  });
});
