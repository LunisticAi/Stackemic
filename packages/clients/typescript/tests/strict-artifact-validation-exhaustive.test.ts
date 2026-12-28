import { describe, expect, it } from 'vitest';

import { assertStrictArtifactV3 } from '../src/strict.js';
import { strictPayload } from './strict-artifact-rejection.test.js';

type MutablePayload = Record<string, any>;

function payload(): MutablePayload {
  return structuredClone(strictPayload) as MutablePayload;
}

function endpoint(raw: MutablePayload): MutablePayload {
  return raw.endpoints['Health.check'];
}

function stack(raw: MutablePayload): MutablePayload {
  return raw.stacks['demo:Health'];
}

const invalidCases: Array<{
  name: string;
  mutate: (raw: MutablePayload) => unknown;
  message: string;
}> = [
  { name: 'non-object payload', mutate: () => null, message: 'Invalid artifacts payload' },
  { name: 'unsupported v2 version', mutate: (raw) => (raw.version = 2), message: 'Unsupported artifact version' },
  { name: 'non-string generation time', mutate: (raw) => (raw.generated_at = 0), message: 'Invalid generated_at' },
  { name: 'missing application', mutate: (raw) => delete raw.application, message: 'Missing application' },
  { name: 'missing application id', mutate: (raw) => (raw.application.id = ''), message: 'Application missing id' },
  { name: 'missing application root', mutate: (raw) => (raw.application.root = ''), message: 'Application missing root' },
  { name: 'missing applications', mutate: (raw) => delete raw.applications, message: 'Missing applications' },
  { name: 'invalid applications type', mutate: (raw) => (raw.applications = []), message: 'Invalid applications: expected object' },
  {
    name: 'invalid application mode',
    mutate: (raw) => (raw.applications.billing = {
      mode: 'invalid',
      mount_path: null,
      project_key: 'billing',
      source_project_key: 'billing',
    }),
    message: 'Application has invalid mode',
  },
  {
    name: 'merged application runtime identity',
    mutate: (raw) => (raw.applications.billing = {
      mode: 'merge',
      mount_path: null,
      project_key: 'billing',
      source_project_key: 'billing',
    }),
    message: 'Merged application has invalid runtime identity',
  },
  {
    name: 'preserved application artifacts',
    mutate: (raw) => (raw.applications.billing = {
      mode: 'preserve',
      mount_path: '/apps/billing',
      project_key: 'billing',
      source_project_key: 'billing',
    }),
    message: 'Preserved application missing artifacts',
  },
  { name: 'missing base URL', mutate: (raw) => delete raw.base_url, message: 'Missing base_url' },
  { name: 'missing endpoints', mutate: (raw) => delete raw.endpoints, message: 'Missing endpoints' },
  { name: 'missing stacks', mutate: (raw) => delete raw.stacks, message: 'Missing stacks' },
  { name: 'missing exports', mutate: (raw) => delete raw.exports, message: 'Missing exports' },
  { name: 'missing models', mutate: (raw) => delete raw.models, message: 'Missing models' },
  { name: 'missing schemas', mutate: (raw) => delete raw.schemas, message: 'Missing schemas' },
  { name: 'invalid model', mutate: (raw) => (raw.models['demo:Health'] = null), message: 'Invalid model payload' },
  { name: 'model module', mutate: (raw) => (raw.models['demo:Health'].module = ''), message: 'Model missing canonical identity' },
  { name: 'model name', mutate: (raw) => (raw.models['demo:Health'].name = ''), message: 'Model missing canonical identity' },
  { name: 'invalid endpoint', mutate: (raw) => (raw.endpoints['Health.check'] = null), message: 'Invalid endpoint payload' },
  { name: 'endpoint id', mutate: (raw) => (endpoint(raw).id = ''), message: 'Endpoint missing id' },
  { name: 'endpoint identity', mutate: (raw) => (endpoint(raw).id = 'Other.check'), message: 'Endpoint identity contradicts key' },
  { name: 'endpoint method', mutate: (raw) => (endpoint(raw).method = 'TRACE'), message: 'Endpoint has invalid method' },
  { name: 'endpoint path', mutate: (raw) => (endpoint(raw).path = ''), message: 'Endpoint missing path' },
  { name: 'path params container', mutate: (raw) => (endpoint(raw).path_params = null), message: 'invalid path_params' },
  { name: 'path params item', mutate: (raw) => (endpoint(raw).path_params = ['']), message: 'invalid path_params' },
  { name: 'query params container', mutate: (raw) => (endpoint(raw).query_params = null), message: 'invalid query_params' },
  { name: 'query params item', mutate: (raw) => (endpoint(raw).query_params = [1]), message: 'invalid query_params' },
  { name: 'request required', mutate: (raw) => delete endpoint(raw).request_required, message: 'Endpoint missing request_required' },
  { name: 'response transport', mutate: (raw) => (endpoint(raw).response_transport = 'xml'), message: 'invalid response_transport' },
  { name: 'stream schema property', mutate: (raw) => delete endpoint(raw).stream_item_schema, message: 'missing stream_item_schema' },
  { name: 'related methods container', mutate: (raw) => (endpoint(raw).related_methods = null), message: 'missing related_methods' },
  { name: 'options', mutate: (raw) => (endpoint(raw).options = null), message: 'missing options' },
  { name: 'stream option mismatch', mutate: (raw) => (endpoint(raw).options.stream = true), message: 'stream transport/options mismatch' },
  {
    name: 'stream schema',
    mutate: (raw) => {
      endpoint(raw).response_transport = 'sse';
      endpoint(raw).options.stream = true;
    },
    message: 'Streaming endpoint missing stream_item_schema',
  },
  {
    name: 'stream status',
    mutate: (raw) => {
      endpoint(raw).response_transport = 'sse';
      endpoint(raw).options.stream = true;
      endpoint(raw).stream_item_schema = {};
      endpoint(raw).success_status = '204';
    },
    message: 'Streaming endpoint cannot use success status 204',
  },
  { name: 'unary stream schema', mutate: (raw) => (endpoint(raw).stream_item_schema = {}), message: 'Unary endpoint has stream_item_schema' },
  { name: 'error contract', mutate: (raw) => (endpoint(raw).error_contract = null), message: 'missing error_contract' },
  { name: 'error contract entry', mutate: (raw) => (endpoint(raw).error_contract = { bad: {} }), message: 'entry missing description' },
  { name: 'related method shape', mutate: (raw) => (endpoint(raw).related_methods = [null]), message: 'related method is invalid' },
  { name: 'related model id', mutate: (raw) => (endpoint(raw).related_methods = [{}]), message: 'related method missing model_id' },
  {
    name: 'related model name',
    mutate: (raw) => (endpoint(raw).related_methods = [{ model_id: 'demo:Health' }]),
    message: 'related method missing model_name',
  },
  {
    name: 'related export',
    mutate: (raw) => (endpoint(raw).related_methods = [{ model_id: 'demo:Health', model_name: 'Health' }]),
    message: 'related method missing export_name',
  },
  {
    name: 'related method name',
    mutate: (raw) => (endpoint(raw).related_methods = [{ model_id: 'demo:Health', model_name: 'Health', export_name: 'HealthStack' }]),
    message: 'related method missing method_name',
  },
  {
    name: 'related init schema',
    mutate: (raw) => (endpoint(raw).related_methods = [{ model_id: 'demo:Health', model_name: 'Health', export_name: 'HealthStack', method_name: 'check' }]),
    message: 'related method missing init_schema',
  },
  {
    name: 'related result schema',
    mutate: (raw) => (endpoint(raw).related_methods = [{ model_id: 'demo:Health', model_name: 'Health', export_name: 'HealthStack', method_name: 'check', init_schema: null }]),
    message: 'related method missing result_schema',
  },
  { name: 'invalid stack', mutate: (raw) => (raw.stacks['demo:Health'] = null), message: 'Invalid stack payload' },
  { name: 'unknown stack model', mutate: (raw) => (raw.models = {}), message: 'Stack identity references unknown model' },
  { name: 'stack export', mutate: (raw) => (stack(raw).export_name = ''), message: 'Stack missing export_name' },
  { name: 'stack model name', mutate: (raw) => (stack(raw).model_name = ''), message: 'Stack missing model_name' },
  { name: 'stack module', mutate: (raw) => (stack(raw).module = ''), message: 'Stack missing module' },
  { name: 'stack model ids', mutate: (raw) => (stack(raw).model_ids = null), message: 'Stack missing model_ids' },
  { name: 'stack constellation ids', mutate: (raw) => (stack(raw).constellation_ids = null), message: 'Stack missing constellation_ids' },
  { name: 'stack surface ids', mutate: (raw) => (stack(raw).surface_ids = null), message: 'Stack missing surface_ids' },
  { name: 'stack endpoint ids', mutate: (raw) => (stack(raw).endpoint_ids = null), message: 'Stack missing endpoint_ids' },
  { name: 'invalid primary id', mutate: (raw) => (stack(raw).primary_model_id = 'Health'), message: 'invalid primary_model_id' },
  { name: 'unknown primary model', mutate: (raw) => (stack(raw).primary_model_id = 'demo:Other'), message: 'references unknown model' },
  { name: 'primary omitted from models', mutate: (raw) => (stack(raw).model_ids = []), message: 'not included in model_ids' },
  { name: 'duplicate model id', mutate: (raw) => (stack(raw).model_ids = ['demo:Health', 'demo:Health']), message: 'model_ids contains duplicates' },
  { name: 'unknown model id', mutate: (raw) => (stack(raw).model_ids = ['demo:Health', 'demo:Other']), message: 'references unknown model' },
  { name: 'duplicate constellation id', mutate: (raw) => (stack(raw).constellation_ids = ['demo:Other', 'demo:Other']), message: 'invalid constellation_ids' },
  { name: 'invalid surface id', mutate: (raw) => (stack(raw).surface_ids = ['bad']), message: 'invalid surface_ids' },
  { name: 'invalid method', mutate: (raw) => (stack(raw).methods.check = null), message: 'Invalid stack method payload' },
  { name: 'unknown method endpoint', mutate: (raw) => (stack(raw).methods.check.endpoint_id = 'Missing'), message: 'references unknown endpoint' },
  { name: 'method path params', mutate: (raw) => (stack(raw).methods.check.path_params = null), message: 'method missing or invalid path_params' },
  { name: 'method query params', mutate: (raw) => (stack(raw).methods.check.query_params = null), message: 'method missing or invalid query_params' },
  { name: 'method body flag', mutate: (raw) => delete stack(raw).methods.check.has_body, message: 'method missing has_body' },
  { name: 'endpoint id mismatch', mutate: (raw) => (stack(raw).endpoint_ids = []), message: 'endpoint_ids do not match methods' },
  { name: 'invalid export name', mutate: (raw) => (raw.exports = { '': 'demo:Health' }), message: 'Invalid export name' },
  { name: 'non-string export', mutate: (raw) => (raw.exports.HealthStack = 42), message: 'Export references unknown stack' },
  { name: 'contradictory export', mutate: (raw) => (stack(raw).export_name = 'Other'), message: 'Export name contradicts stack export_name' },
  { name: 'missing exact export', mutate: (raw) => (raw.exports = {}), message: 'Exports do not exactly match stack identities' },
];

describe('strict artifact validator exhaustive failure contracts', () => {
  for (const testCase of invalidCases) {
    it(testCase.name, () => {
      const raw = payload();
      const result = testCase.mutate(raw);
      const candidate = testCase.name === 'non-object payload' ? result : raw;
      expect(() => assertStrictArtifactV3(candidate)).toThrow(testCase.message);
    });
  }

  it('accepts an artifact without generation metadata', () => {
    const raw = payload();
    delete raw.generated_at;
    delete raw.etag;

    expect(() => assertStrictArtifactV3(raw)).not.toThrow();
  });

  it('rejects cyclic preserved application artifacts', () => {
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
    };
    child.applications.root = {
      mode: 'preserve',
      mount_path: '/api',
      project_key: raw.application.id,
      source_project_key: raw.application.id,
      artifacts: raw,
    };
    expect(() => assertStrictArtifactV3(raw)).toThrow('Application artifacts contain a cycle');
  });
});

describe('peer_routes validation', () => {
  const withRoutes = (routes: unknown): MutablePayload => {
    const raw = payload();
    raw.peer_routes = routes;
    return raw;
  };

  it('accepts a valid peer route and none', () => {
    expect(() => assertStrictArtifactV3(payload())).not.toThrow();
    expect(() =>
      assertStrictArtifactV3(withRoutes({ r: { kind: 'call', endpoint_id: 'Health.check' } }))
    ).not.toThrow();
  });

  it.each([
    ['a non-object', [], /Invalid peer_routes/],
    ['an empty route id', { '': { kind: 'call', endpoint_id: 'Health.check' } }, /Invalid peer route id/],
    ['a non-object entry', { r: [] }, /Invalid peer route: r/],
    ['a missing field', { r: { kind: 'call' } }, /Invalid peer route fields: r/],
    ['an extra field', { r: { kind: 'call', endpoint_id: 'Health.check', x: 1 } }, /Invalid peer route fields: r/],
    ['an unknown kind', { r: { kind: 'other', endpoint_id: 'Health.check' } }, /Invalid peer route kind: r/],
    ['an unknown endpoint', { r: { kind: 'call', endpoint_id: 'Nope' } }, /unknown endpoint: r/],
  ])('rejects %s', (_name, routes, message) => {
    expect(() => assertStrictArtifactV3(withRoutes(routes))).toThrow(message);
  });
});
