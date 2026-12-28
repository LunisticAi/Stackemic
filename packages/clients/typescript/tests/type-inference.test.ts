import { describe, expectTypeOf, it } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import type { StackemicMethodOptions } from '../src/runtime.js';
import type { StackemicClientArtifacts } from '../src/types.js';

const artifacts = {
  version: 3,
  generated_at: new Date().toISOString(),
  application: { id: 'test-app', root: '/tmp/test-app' },
  applications: {},
  base_url: '/api',
  endpoints: {
    'Thing.get': {
      id: 'Thing.get',
      method: 'GET',
      path: '/things/{id}',
      summary: null,
      description: null,
      tags: [],
      path_params: ['id'],
      query_params: ['setup'],
      query_param_schemas: {
        setup: {
          'x-stackemic-query-encoding': 'json',
          type: 'object',
          properties: {
            setup_id: { type: 'string' },
            revision: { type: 'integer' }
          },
          required: ['setup_id', 'revision'],
          additionalProperties: false
        }
      },
      request_required: false,
      request_schema: null,
      response_schema: {
        type: 'object',
        properties: {
          id: { type: 'string' },
          active: { type: 'boolean' }
        },
        required: ['id'],
        additionalProperties: false
      },
      response_transport: 'json',
      stream_item_schema: null,
      success_status: '200',
      options: {},
      error_contract: {},
      related_methods: [],
    },
    'Thing.create': {
      id: 'Thing.create',
      method: 'POST',
      path: '/things',
      summary: null,
      description: null,
      tags: [],
      path_params: [],
      query_params: ['notify'],
      required_query_params: ['notify'],
      query_param_schemas: { notify: { type: 'boolean' } },
      request_required: true,
      request_schema: {
        type: 'object',
        properties: {
          name: { type: 'string' },
          active: { type: 'boolean' }
        },
        required: ['name'],
        additionalProperties: false
      },
      response_schema: {
        type: 'object',
        properties: {
          id: { type: 'string' },
          name: { type: 'string' }
        },
        required: ['id', 'name'],
        additionalProperties: false
      },
      response_transport: 'json',
      stream_item_schema: null,
      success_status: '201',
      options: {},
      error_contract: {},
      related_methods: [],
    },
    'Override.fetch': {
      id: 'Override.fetch',
      method: 'GET',
      path: '/override',
      summary: null,
      description: null,
      tags: [],
      path_params: [],
      query_params: [],
      request_required: false,
      request_schema: null,
      response_schema: {
        type: 'object',
        properties: {
          ok: { const: true }
        },
        required: ['ok'],
        additionalProperties: false
      },
      response_transport: 'json',
      stream_item_schema: null,
      success_status: '200',
      options: {},
      error_contract: {},
      related_methods: [],
    }
  },
  stacks: {
    'thing.models:Thing': {
      export_name: 'ThingStack',
      model_name: 'Thing',
      module: 'thing.models',
      primary_model_id: 'thing.models:Thing',
      model_ids: ['thing.models:Thing'],
      constellation_ids: [],
      surface_ids: [],
      endpoint_ids: ['Thing.get', 'Thing.create'],
      methods: {
        get: {
          endpoint_id: 'Thing.get',
          http_method: 'GET',
          path: '/things/{id}',
          path_params: ['id'],
          query_params: ['setup'],
          query_param_schemas: {
            setup: {
              'x-stackemic-query-encoding': 'json',
              type: 'object',
              properties: {
                setup_id: { type: 'string' },
                revision: { type: 'integer' }
              },
              required: ['setup_id', 'revision'],
              additionalProperties: false
            }
          },
          has_body: false,
          request_schema: {
            type: 'object',
            properties: {
              id: { type: 'string' },
              setup: {
                type: 'object',
                properties: {
                  setup_id: { type: 'string' },
                  revision: { type: 'integer' }
                },
                required: ['setup_id', 'revision'],
                additionalProperties: false
              }
            },
            required: ['id', 'setup'],
            additionalProperties: false
          },
          success_status: '200',
          response_schema: {
            type: 'object',
            properties: {
              id: { type: 'string' },
              active: { type: 'boolean' }
            },
            required: ['id'],
            additionalProperties: false
          }
        },
        create: {
          endpoint_id: 'Thing.create',
          http_method: 'POST',
          path: '/things',
          path_params: [],
          query_params: ['notify'],
          required_query_params: ['notify'],
          query_param_schemas: { notify: { type: 'boolean' } },
          has_body: true,
          request_schema: {
            type: 'object',
            properties: {
              name: { type: 'string' },
              active: { type: 'boolean' }
            },
            required: ['name'],
            additionalProperties: false
          },
          response_schema: {
            type: 'object',
            properties: {
              id: { type: 'string' },
              name: { type: 'string' }
            },
            required: ['id', 'name'],
            additionalProperties: false
          }
        }
      }
    },
    'thing.models:Override': {
      export_name: 'OverrideStack',
      model_name: 'Override',
      module: 'thing.models',
      primary_model_id: 'thing.models:Override',
      model_ids: ['thing.models:Override'],
      constellation_ids: [],
      surface_ids: [],
      endpoint_ids: ['Override.fetch'],
      methods: {
        fetch: {
          endpoint_id: 'Override.fetch',
          http_method: 'GET',
          path: '/override',
          path_params: [],
          query_params: [],
          has_body: false
        }
      }
    }
  },
  exports: {
    ThingStack: 'thing.models:Thing',
    OverrideStack: 'thing.models:Override'
  },
  models: {
    'thing.models:Thing': { module: 'thing.models', name: 'Thing' },
    'thing.models:Override': { module: 'thing.models', name: 'Override' }
  },
  schemas: {}
} as const satisfies StackemicClientArtifacts;

describe('typed results', () => {
  const stackemic = createStackemicClient(artifacts);

  it('infers response types from JSON schema', () => {
    type Result = Awaited<ReturnType<typeof stackemic.ThingStack.get>>;
    expectTypeOf<Result>().toEqualTypeOf<{ id: string; active?: boolean }>();
  });

  it('uses the endpoint response schema as the only result authority', () => {
    type OverrideResult = Awaited<ReturnType<typeof stackemic.OverrideStack.fetch>>;
    expectTypeOf<OverrideResult>().toEqualTypeOf<{ ok: true }>();
  });

  it('does not accept a caller-supplied response type', () => {
    if (false) {
      // @ts-expect-error result types are derived from the endpoint schema
      void stackemic.client.request<'Thing.get', { spoofed: true }>('Thing.get', {
        pathParams: { id: '42' },
      });
    }
  });

  it('supports typing aliases from Parameters<...>[0]', () => {
    type GetInit = Parameters<typeof stackemic.ThingStack.get>[0];
    expectTypeOf<GetInit['id']>().toEqualTypeOf<string | number>();
    const init: GetInit = { id: '42' };
  });

  it('infers structured query parameter types from their schemas', () => {
    type GetInit = Parameters<typeof stackemic.ThingStack.get>[0];
    expectTypeOf<GetInit['setup']>().toEqualTypeOf<
      { setup_id: string; revision: number }
    >();
    const init: GetInit = {
      id: '42',
      setup: { setup_id: 'agno-local', revision: 1 },
    };
    if (false) {
      // @ts-expect-error required query parameters must remain required
      void stackemic.ThingStack.get({ id: '42' });
    }
  });

  it('uses flat payload typing for body endpoints', () => {
    type CreateInit = Parameters<typeof stackemic.ThingStack.create>[0];
    expectTypeOf<CreateInit['name']>().toEqualTypeOf<string>();
    expectTypeOf<CreateInit['active']>().toEqualTypeOf<boolean | undefined>();
    expectTypeOf<CreateInit['notify']>().toEqualTypeOf<boolean>();
    const payload: CreateInit = { name: 'Widget', active: true, notify: true };
    if (false) {
      // @ts-expect-error required query parameters remain required with body schemas
      void stackemic.ThingStack.create({ name: 'Widget' });
    }
  });

  it('types request options as a separate second argument', () => {
    type CreateOptions = Parameters<typeof stackemic.ThingStack.create>[1];
    expectTypeOf<CreateOptions>().toEqualTypeOf<StackemicMethodOptions | undefined>();
  });
});
