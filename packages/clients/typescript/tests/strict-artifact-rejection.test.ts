import { describe, expect, it } from 'vitest';

import { createStackemicClient } from '../src/bundle.js';
import { assertStrictArtifactV3 } from '../src/strict.js';
import type { StackemicClientArtifacts } from '../src/types.js';

export const strictPayload: StackemicClientArtifacts = {
  version: 3,
  generated_at: new Date().toISOString(),
  application: { id: 'test-app', root: '/tmp/test-app' },
  applications: {},
  base_url: '/api',
  endpoints: {
    'Health.check': {
      id: 'Health.check',
      method: 'GET',
      path: '/health',
      summary: null,
      description: null,
      tags: [],
      path_params: [],
      query_params: [],
      request_required: false,
      request_schema: null,
      response_schema: null,
      response_transport: 'json',
      stream_item_schema: null,
      success_status: '200',
      options: {},
      error_contract: {},
      related_methods: [],
    },
  },
  stacks: {
    'demo:Health': {
      export_name: 'HealthStack',
      model_name: 'Health',
      module: 'demo',
      primary_model_id: 'demo:Health',
      model_ids: ['demo:Health'],
      constellation_ids: [],
      surface_ids: [],
      endpoint_ids: ['Health.check'],
      methods: {
        check: {
          endpoint_id: 'Health.check',
          http_method: 'GET',
          path: '/health',
          path_params: [],
          query_params: [],
          has_body: false,
        },
      },
    },
  },
  exports: {
    HealthStack: 'demo:Health',
  },
  models: {
    'demo:Health': {
      name: 'Health',
      module: 'demo',
    },
  },
  schemas: {},
};

describe('strict artifact rejection', () => {
  it('rejects v1 endpoint-map payloads', () => {
    const v1 = 1;
    const legacy = {
      version: v1,
      ['endpoint' + '_map']: {},
      stacks: {},
      exports: {},
      models: {},
      schemas: {},
    };
    expect(() => assertStrictArtifactV3(legacy)).toThrow(/Unsupported artifact version:/);
    expect(() => createStackemicClient(legacy as any)).toThrow(/Unsupported artifact version:/);
  });

  it('rejects strict v2 payloads', () => {
    const v2 = structuredClone(strictPayload) as any;
    v2.version = 2;
    expect(() => assertStrictArtifactV3(v2)).toThrow(/Unsupported artifact version:/);
  });

  it('accepts strict v3 payloads without inferred-mode metadata', () => {
    expect(() => assertStrictArtifactV3(strictPayload)).not.toThrow();
    const bundle = createStackemicClient(strictPayload);
    expect(bundle.client.resolve('Health.check').method).toBe('GET');
  });

  it('accepts valid endpoint autostart metadata', () => {
    const valid = structuredClone(strictPayload);
    valid.endpoints['Health.check'].options.autostart = ['worker'];
    valid.endpoints['Health.check'].options.autostart_scope = 'application';

    expect(() => assertStrictArtifactV3(valid)).not.toThrow();
  });

  it.each([
    'worker',
    [],
    [''],
    ['worker', 'worker'],
  ])('rejects invalid endpoint autostart metadata: %j', (autostart) => {
    const invalid = structuredClone(strictPayload) as any;
    invalid.endpoints['Health.check'].options.autostart = autostart;

    expect(() => assertStrictArtifactV3(invalid)).toThrow(
      'Endpoint has invalid autostart: Health.check'
    );
  });

  it('accepts valid endpoint idempotency metadata', () => {
    const valid = structuredClone(strictPayload);
    valid.endpoints['Health.check'].method = 'POST';
    valid.stacks['demo:Health'].methods.check.http_method = 'POST';
    valid.endpoints['Health.check'].options.idempotency = {
      enabled: true,
      scope: 'tenant',
      ttl_seconds: 60,
    };

    expect(() => assertStrictArtifactV3(valid)).not.toThrow();
  });

  it.each([
    true,
    {},
    { enabled: false, scope: 'application' },
    { enabled: true, scope: 'application' },
    { enabled: true, scope: 'unknown' },
    { enabled: true, scope: 'application', ttl_seconds: 0 },
  ])('rejects invalid endpoint idempotency metadata: %j', (idempotency) => {
    const invalid = structuredClone(strictPayload) as any;
    invalid.endpoints['Health.check'].options.idempotency = idempotency;

    expect(() => assertStrictArtifactV3(invalid)).toThrow(/idempotency/);
  });

  it('rejects stream idempotency metadata', () => {
    const invalid = structuredClone(strictPayload) as any;
    invalid.endpoints['Health.check'].method = 'POST';
    invalid.endpoints['Health.check'].response_transport = 'sse';
    invalid.endpoints['Health.check'].stream_item_schema = { type: 'string' };
    invalid.endpoints['Health.check'].options = {
      stream: true,
      idempotency: { enabled: true, scope: 'application' },
    };
    invalid.stacks['demo:Health'].methods.check.http_method = 'POST';

    expect(() => assertStrictArtifactV3(invalid)).toThrow(
      'Streaming endpoint cannot enable idempotency: Health.check'
    );
  });

  it('rejects parameters assigned to query and body', () => {
    const invalid = {
      ...strictPayload,
      endpoints: {
        ...strictPayload.endpoints,
        'Search.search': {
          ...strictPayload.endpoints['Health.check'],
          id: 'Search.search',
          method: 'POST',
          path: '/runs/{run_id}/search',
          path_params: ['run_id'],
          query_params: ['payload'],
          request_required: true,
          request_schema: {
            type: 'object',
            properties: {
              payload: { type: 'object' },
            },
            required: ['payload'],
          },
        },
      },
    };

    expect(() => assertStrictArtifactV3(invalid as any)).toThrow(
      'Endpoint parameter appears in multiple transport locations: Search.search.payload'
    );
  });

  it('rejects stack-method transport metadata that diverges from its endpoint', () => {
    const invalid = {
      ...strictPayload,
      stacks: {
        ...strictPayload.stacks,
        'demo:Health': {
          ...strictPayload.stacks['demo:Health'],
          methods: {
            check: {
              ...strictPayload.stacks['demo:Health'].methods.check,
              query_params: ['payload'],
            },
          },
        },
      },
    };

    expect(() => assertStrictArtifactV3(invalid as any)).toThrow(
      'Stack method transport metadata does not match endpoint: demo:Health.check'
    );
  });

  it('accepts a path-only method init schema without treating it as a body', () => {
    const valid = {
      ...strictPayload,
      endpoints: {
        ...strictPayload.endpoints,
        'Health.check': {
          ...strictPayload.endpoints['Health.check'],
          method: 'POST',
          path: '/health/{check_id}',
          path_params: ['check_id'],
          request_schema: null,
        },
      },
      stacks: {
        ...strictPayload.stacks,
        'demo:Health': {
          ...strictPayload.stacks['demo:Health'],
          methods: {
            check: {
              ...strictPayload.stacks['demo:Health'].methods.check,
              http_method: 'POST',
              path: '/health/{check_id}',
              path_params: ['check_id'],
              request_schema: {
                type: 'object',
                properties: { check_id: { type: 'string' } },
                required: ['check_id'],
              },
            },
          },
        },
      },
    };

    expect(() => assertStrictArtifactV3(valid as any)).not.toThrow();
  });

  it('rejects model keys that contradict canonical module identity', () => {
    const invalid = {
      ...strictPayload,
      models: {
        'other:Health': strictPayload.models['demo:Health'],
      },
    };

    expect(() => assertStrictArtifactV3(invalid as any)).toThrow(
      'Model identity contradicts key: other:Health'
    );
  });

  it('rejects incomplete stack identity and ownership metadata', () => {
    const invalid = {
      ...strictPayload,
      stacks: {
        'demo:Health': {
          export_name: 'HealthStack',
          model_name: 'Health',
          module: 'demo',
          methods: strictPayload.stacks['demo:Health'].methods,
        },
      },
    };

    expect(() => assertStrictArtifactV3(invalid as any)).toThrow(
      'Stack missing primary_model_id: demo:Health'
    );
  });

  it('rejects export aliases that do not point to their exact stack identity', () => {
    const invalid = {
      ...strictPayload,
      exports: {
        HealthStack: 'demo:Missing',
      },
    };

    expect(() => assertStrictArtifactV3(invalid as any)).toThrow(
      'Export references unknown stack: HealthStack'
    );
  });
});
