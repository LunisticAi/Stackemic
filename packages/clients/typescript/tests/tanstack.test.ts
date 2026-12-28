import { describe, expect, it } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { toRuntimeEndpointMap } from '../src/strict.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

function makeArtifacts() {
  return makeStrictArtifact({
    endpoints: {
      'Item.list': {
        id: 'Item.list',
        method: 'GET',
        path: '/items',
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
      'demo:Item': {
        export_name: 'Item',
        model_name: 'Item',
        module: 'demo',
        methods: {
          list: {
            endpoint_id: 'Item.list',
            http_method: 'GET',
            path: '/items',
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: {
      Item: 'demo:Item',
    },
    models: {
      'demo:Item': {
        module: 'demo',
        name: 'Item',
      },
    },
    schemas: {},
  });
}

describe('TanStack helpers', () => {
  it('prefetch calls queryClient.prefetchQuery with generated options', async () => {
    const bundle = makeArtifacts();
    const stackemic = createStackemicClient(bundle);
    let helpers: any = (stackemic as any).plugin?.helpers;
    if (!helpers) {
      const mod = await import('@lunisticai/stackemic-tanstack');
      helpers = mod.createTanstackHelpersFactory(toRuntimeEndpointMap(bundle))(stackemic.client);
    }
    let called = false;
    const qc = {
      prefetchQuery: (opts: any) => {
        called = true;
        expect(opts.queryKey[0]).toBe('stackemic');
        return Promise.resolve();
      },
      invalidateQueries: () => Promise.resolve(),
    } as any;
    await helpers.prefetch(qc, 'Item.list');
    expect(called).toBe(true);
  });
});
