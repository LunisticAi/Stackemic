import { describe, expect, it } from 'vitest';

import {
  assertStrictArtifactV3,
  contractArtifacts,
  toRuntimeEndpointMap,
} from '../src/strict.js';
import { strictPayload } from './strict-artifact-rejection.test.js';

type MutablePayload = Record<string, any>;
type Mutation = (raw: MutablePayload) => void;

const payload = (): MutablePayload =>
  structuredClone(strictPayload) as MutablePayload;
const endpoint = (raw: MutablePayload): MutablePayload =>
  raw.endpoints['Health.check'];

function withPreserved(change: MutablePayload = {}): MutablePayload {
  const raw = payload();
  const child = payload();
  child.application.id = 'billing';
  child.base_url = '/apps/billing';
  raw.applications.billing = {
    mode: 'preserve',
    mount_path: '/apps/billing',
    project_key: 'billing',
    source_project_key: 'billing',
    artifacts: child,
    ...change,
  };
  return raw;
}

function expectRejection(mutate: Mutation, message: string): void {
  const raw = payload();
  mutate(raw);
  expect(() => assertStrictArtifactV3(raw)).toThrow(message);
}

describe('applications of a strict artifact', () => {
  it('accepts a preserved application and a merged application', () => {
    const raw = withPreserved();
    raw.applications.admin = {
      mode: 'merge',
      mount_path: null,
      project_key: 'test-app',
      source_project_key: 'admin',
    };
    expect(() => assertStrictArtifactV3(raw)).not.toThrow();
  });

  it.each([
    [{ mount_path: null }, 'invalid mount_path'],
    [{ mount_path: 'apps/billing' }, 'invalid mount_path'],
    [{ project_key: 'test-app' }, 'must keep a distinct project key'],
    [{ project_key: 'other' }, 'artifact identity mismatch'],
    [{ artifacts: {} }, 'artifact identity mismatch'],
    [{ mount_path: '/other' }, 'artifact mount mismatch'],
    [{ project_key: '' }, 'invalid project identity'],
    [{ source_project_key: '' }, 'invalid project identity'],
  ])('rejects a preserved application with %j', (change, message) => {
    expect(() => assertStrictArtifactV3(withPreserved(change))).toThrow(message);
  });

  it('rejects a merged application with artifacts and an entry without a name', () => {
    expectRejection((raw) => {
      raw.applications.admin = {
        mode: 'merge',
        mount_path: null,
        project_key: 'test-app',
        source_project_key: 'admin',
        artifacts: {},
      };
    }, 'Merged application must not embed artifacts: admin');
    expectRejection((raw) => {
      raw.applications[' '] = {};
    }, 'Invalid application registry entry');
    expectRejection((raw) => {
      raw.applications.admin = null;
    }, 'Invalid application registry entry: admin');
  });

  it('removes the generation metadata at each application level', () => {
    const raw = withPreserved();
    raw.etag = 'root';
    raw.applications.billing.artifacts.etag = 'child';
    raw.applications.admin = { mode: 'merge' };

    const contract = contractArtifacts(raw as never) as MutablePayload;

    expect(contract).not.toHaveProperty('etag');
    expect(contract).not.toHaveProperty('generated_at');
    expect(contract.applications.billing.artifacts).not.toHaveProperty('etag');
    expect(contract.applications.admin).toEqual({ mode: 'merge' });
  });
});

describe('endpoints of a strict artifact', () => {
  const bodySchema = { type: 'object', properties: { name: {} } };
  const options =
    (value: MutablePayload, method = 'POST'): Mutation =>
    (raw) => {
      endpoint(raw).method = method;
      endpoint(raw).options = value;
    };

  it.each<[string, Mutation, string]>([
    ['a model key that differs from its identity', (raw) => {
      raw.models['demo:Health'].name = 'Other';
    }, 'Model identity contradicts key'],
    ['a required query parameter that is not declared', (raw) => {
      endpoint(raw).required_query_params = ['page'];
    }, 'references unknown query parameter'],
    ['a WebSocket method with a JSON response', (raw) => {
      endpoint(raw).method = 'WEBSOCKET';
    }, 'WebSocket transport/method mismatch'],
    ['a WebSocket endpoint with an HTTP status', (raw) => {
      Object.assign(endpoint(raw), { method: 'WEBSOCKET', response_transport: 'websocket' });
    }, 'WebSocket endpoint has HTTP response/body metadata'],
    ['a parameter in the path and in the query', (raw) => {
      Object.assign(endpoint(raw), { path_params: ['id'], query_params: ['id'] });
    }, 'multiple transport locations: Health.check.id'],
    ['a parameter in the query and in the body', (raw) => {
      Object.assign(endpoint(raw), { method: 'POST', query_params: ['name'], request_schema: bodySchema });
    }, 'multiple transport locations: Health.check.name'],
    ['an autostart value that is not a list', options({ autostart: 'worker' }), 'invalid autostart'],
    ['an empty autostart list', options({ autostart: [] }), 'invalid autostart'],
    ['an autostart name with a space', options({ autostart: ['worker '] }), 'invalid autostart'],
    ['a repeated autostart name', options({ autostart: ['a', 'a'] }), 'invalid autostart'],
    ['an unknown autostart scope', options({ autostart: ['a'], autostart_scope: 'planet' }), 'invalid autostart_scope'],
    ['idempotency that is not enabled', options({ idempotency: { enabled: false } }), 'invalid idempotency'],
    ['an unknown idempotency scope', options({ idempotency: { enabled: true, scope: 'planet' } }), 'invalid idempotency scope'],
    ['an idempotency time of zero', options({ idempotency: { enabled: true, scope: 'root', ttl_seconds: 0 } }), 'invalid idempotency ttl_seconds'],
    ['idempotency on a read', options({ idempotency: { enabled: true, scope: 'root' } }, 'GET'), 'requires a mutation method'],
    ['idempotency on a stream', (raw) => {
      options({ stream: true, idempotency: { enabled: true, scope: 'root', ttl_seconds: 60 } })(raw);
      endpoint(raw).response_transport = 'sse';
    }, 'Streaming endpoint cannot enable idempotency'],
    ['a stack method that differs from its endpoint', (raw) => {
      raw.stacks['demo:Health'].methods.check.path = '/other';
    }, 'transport metadata does not match endpoint'],
    ['two stacks with one export name', (raw) => {
      raw.models['demo:Other'] = { name: 'Other', module: 'demo' };
      raw.stacks['demo:Other'] = {
        ...structuredClone(raw.stacks['demo:Health']),
        primary_model_id: 'demo:Other',
        model_ids: ['demo:Other'],
      };
    }, 'Duplicate stack export_name: HealthStack'],
  ])('rejects %s', (_name, mutate, message) => expectRejection(mutate, message));

  it('gives the runtime the body flag and the query schemas', () => {
    const raw = payload();
    Object.assign(endpoint(raw), {
      method: 'POST',
      query_params: ['page'],
      query_param_schemas: { page: { type: 'integer' } },
      request_required: true,
    });
    expect(toRuntimeEndpointMap(raw as never)['Health.check']).toMatchObject({
      hasBody: true,
      queryParams: ['page'],
      queryParamSchemas: { page: { type: 'integer' } },
    });
    expect(toRuntimeEndpointMap({} as never)).toEqual({});
  });
});

describe('client surfaces of a strict artifact', () => {
  const withSurface = (data: unknown): MutablePayload => {
    const raw = payload();
    raw.client_surfaces = { demo: { version: 1, data } };
    return raw;
  };

  it('accepts nested JSON values', () => {
    const raw = withSurface([null, 'a', true, 1, { b: [1, null, 'c', { d: false }] }, [[2], { e: 3 }]]);
    expect(() => assertStrictArtifactV3(raw)).not.toThrow();
  });

  it.each([
    [[], 'Invalid client_surfaces'],
    [{ '': { version: 1 } }, 'Invalid client surface name'],
    [{ demo: { version: '1' } }, 'Invalid client surface envelope: demo'],
    [{ demo: { version: 1.5 } }, 'Invalid client surface envelope: demo'],
    [{ demo: { version: 0 } }, 'Invalid client surface envelope: demo'],
  ])('rejects the surfaces %j', (surfaces, message) => {
    expectRejection((raw) => {
      raw.client_surfaces = surfaces;
    }, message);
  });

  it.each<[string, unknown, string]>([
    ['an infinite number', Infinity, 'demo.data'],
    ['a function', () => 1, 'demo.data'],
    ['a class instance', new Date(), 'demo.data'],
    ['an infinite number in a list', [Infinity], 'demo.data[0]'],
    ['a function in a list', [() => 1], 'demo.data[0]'],
    ['an infinite number in a nested list', [[NaN]], 'demo.data[0][0]'],
    ['a function in a nested list', [[() => 1]], 'demo.data[0][0]'],
  ])('rejects %s', (_name, data, label) => {
    expect(() => assertStrictArtifactV3(withSurface(data))).toThrow(
      `Invalid JSON value: client_surfaces.${label}`
    );
  });

  it('rejects cyclic objects and cyclic lists', () => {
    const record: MutablePayload = {};
    record.self = record;
    expect(() => assertStrictArtifactV3(withSurface(record))).toThrow('Cyclic JSON value');
    const list: unknown[] = [];
    list.push(list);
    expect(() => assertStrictArtifactV3(withSurface([list]))).toThrow('Cyclic JSON value');
  });
});
