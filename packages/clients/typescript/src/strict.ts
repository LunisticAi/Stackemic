import type {
  StackemicClientArtifacts,
  StackemicEndpointArtifactV3,
  StackemicStrictArtifactV3,
} from './types.js';
import type { StackemicEndpointMap, StackemicEndpointSpec } from './runtime.js';

const HTTP_METHODS = new Set([
  'GET',
  'POST',
  'PUT',
  'PATCH',
  'DELETE',
  'WEBSOCKET',
]);
const RESPONSE_TRANSPORTS = new Set([
  'json',
  'text',
  'sse',
  'binary',
  'websocket',
]);

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value));
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item ?? '')).filter(Boolean);
}

function assertNonEmptyString(value: unknown, message: string): void {
  if (typeof value !== 'string' || value.trim().length === 0) {
    throw new Error(message);
  }
}

function assertStringArray(value: unknown, message: string): void {
  if (!Array.isArray(value)) throw new Error(message);
  for (const item of value) {
    if (typeof item !== 'string' || item.trim().length === 0) {
      throw new Error(message);
    }
  }
}

function isCanonicalIdentity(value: unknown): value is string {
  if (typeof value !== 'string' || value.trim() !== value || !value)
    return false;
  const separator = value.indexOf(':');
  return (
    separator > 0 &&
    separator === value.lastIndexOf(':') &&
    separator < value.length - 1
  );
}

function assertUniqueStrings(value: readonly string[], message: string): void {
  if (new Set(value).size !== value.length) throw new Error(message);
}

function hasBody(spec: StackemicEndpointArtifactV3): boolean {
  return (
    ['POST', 'PUT', 'PATCH'].includes(spec.method) &&
    (spec.request_schema !== null || spec.request_required === true)
  );
}

function requestBodyParameterNames(
  endpoint: Record<string, unknown>
): string[] {
  const method = String(
    endpoint.method || endpoint.http_method || ''
  ).toUpperCase();
  if (!['POST', 'PUT', 'PATCH'].includes(method)) return [];
  const schema = endpoint.request_schema;
  if (!isObject(schema) || !isObject(schema.properties)) return [];
  return Object.keys(schema.properties);
}

function assertExclusiveTransportOwnership(
  endpointId: string,
  endpoint: Record<string, unknown>
): void {
  const locations = [
    asStringArray(endpoint.path_params),
    asStringArray(endpoint.query_params),
    requestBodyParameterNames(endpoint),
  ];
  const seen = new Set<string>();
  for (const names of locations) {
    const local = new Set<string>();
    for (const name of names) {
      if (local.has(name) || seen.has(name)) {
        throw new Error(
          `Endpoint parameter appears in multiple transport locations: ${endpointId}.${name}`
        );
      }
      local.add(name);
      seen.add(name);
    }
  }
}

function stringArraysEqual(left: unknown, right: unknown): boolean {
  if (!Array.isArray(left) || !Array.isArray(right)) return false;
  return (
    left.length === right.length &&
    left.every((item, index) => item === right[index])
  );
}

function toRuntimeEndpointSpec(
  endpoint: StackemicEndpointArtifactV3
): StackemicEndpointSpec {
  return {
    id: endpoint.id,
    method: endpoint.method,
    path: endpoint.path,
    pathParams: asStringArray(endpoint.path_params),
    queryParams: asStringArray(endpoint.query_params),
    queryParamSchemas: isObject(endpoint.query_param_schemas)
      ? endpoint.query_param_schemas
      : {},
    hasBody: hasBody(endpoint),
    summary: endpoint.summary,
    successStatus: endpoint.success_status,
    requestSchema: endpoint.request_schema,
    responseSchema: endpoint.response_schema,
    responseTransport: endpoint.response_transport,
    streamItemSchema: endpoint.stream_item_schema,
    requestRequired: endpoint.request_required,
    idempotency: endpoint.options.idempotency,
  };
}

const GENERATION_METADATA_KEYS = new Set(['generated_at', 'etag']);

/**
 * Return the strict contract without generation metadata (`generated_at`, `etag`) at every
 * application level, so generated client output depends only on the contract.
 */
export function contractArtifacts(
  artifacts: StackemicClientArtifacts
): StackemicClientArtifacts {
  const contract = Object.fromEntries(
    Object.entries(artifacts).filter(
      ([key]) => !GENERATION_METADATA_KEYS.has(key)
    )
  ) as unknown as StackemicClientArtifacts;
  const applications = Object.fromEntries(
    Object.entries(artifacts.applications).map(([name, application]) => [
      name,
      application.artifacts
        ? {
            ...application,
            artifacts: contractArtifacts(application.artifacts),
          }
        : application,
    ])
  );
  return { ...contract, applications };
}

export function assertStrictArtifactV3(
  raw: unknown
): asserts raw is StackemicStrictArtifactV3 {
  assertStrictArtifactV3Inner(raw, new Set<object>());
}

function assertStrictArtifactV3Inner(
  raw: unknown,
  ancestors: Set<object>
): asserts raw is StackemicStrictArtifactV3 {
  if (!isObject(raw)) throw new Error('Invalid artifacts payload');
  if (ancestors.has(raw))
    throw new Error('Application artifacts contain a cycle');
  ancestors.add(raw);
  if (raw.version !== 3)
    throw new Error(`Unsupported artifact version: ${String(raw.version)}`);
  if (raw.generated_at !== undefined && typeof raw.generated_at !== 'string') {
    throw new Error('Invalid generated_at');
  }
  if (!isObject(raw.application)) throw new Error('Missing application');
  assertNonEmptyString(raw.application.id, 'Application missing id');
  assertNonEmptyString(raw.application.root, 'Application missing root');
  if (!Object.prototype.hasOwnProperty.call(raw, 'applications')) {
    throw new Error('Missing applications');
  }
  if (!isObject(raw.applications)) {
    throw new Error('Invalid applications: expected object');
  }
  if (typeof raw.base_url !== 'string') throw new Error('Missing base_url');
  if (!isObject(raw.endpoints)) throw new Error('Missing endpoints');
  if (!isObject(raw.stacks)) throw new Error('Missing stacks');
  if (!isObject(raw.exports)) throw new Error('Missing exports');
  if (!isObject(raw.models)) throw new Error('Missing models');
  if (!isObject(raw.schemas)) throw new Error('Missing schemas');
  validateClientSurfaces(raw);
  validatePeerRoutes(raw);

  for (const [name, applicationRaw] of Object.entries(raw.applications)) {
    if (!name.trim() || !isObject(applicationRaw)) {
      throw new Error(`Invalid application registry entry: ${name}`);
    }
    const mode = applicationRaw.mode;
    assertNonEmptyString(
      applicationRaw.project_key,
      `Application has invalid project identity: ${name}`
    );
    assertNonEmptyString(
      applicationRaw.source_project_key,
      `Application has invalid project identity: ${name}`
    );
    if (mode === 'merge') {
      if (
        applicationRaw.mount_path !== null ||
        applicationRaw.project_key !== raw.application.id
      ) {
        throw new Error(
          `Merged application has invalid runtime identity: ${name}`
        );
      }
      if (Object.prototype.hasOwnProperty.call(applicationRaw, 'artifacts')) {
        throw new Error(`Merged application must not embed artifacts: ${name}`);
      }
      continue;
    }
    if (mode !== 'preserve') {
      throw new Error(`Application has invalid mode: ${name}`);
    }
    if (
      typeof applicationRaw.mount_path !== 'string' ||
      !applicationRaw.mount_path.startsWith('/')
    ) {
      throw new Error(`Preserved application has invalid mount_path: ${name}`);
    }
    if (applicationRaw.project_key === raw.application.id) {
      throw new Error(
        `Preserved application must keep a distinct project key: ${name}`
      );
    }
    const childArtifacts = applicationRaw.artifacts;
    if (!isObject(childArtifacts)) {
      throw new Error(`Preserved application missing artifacts: ${name}`);
    }
    if (
      !isObject(childArtifacts.application) ||
      childArtifacts.application.id !== applicationRaw.project_key
    ) {
      throw new Error(
        `Preserved application artifact identity mismatch: ${name}`
      );
    }
    if (childArtifacts.base_url !== applicationRaw.mount_path) {
      throw new Error(`Preserved application artifact mount mismatch: ${name}`);
    }
    assertStrictArtifactV3Inner(childArtifacts, ancestors);
  }

  for (const [modelId, modelRaw] of Object.entries(raw.models)) {
    if (!isObject(modelRaw))
      throw new Error(`Invalid model payload: ${modelId}`);
    assertNonEmptyString(
      modelRaw.module,
      `Model missing canonical identity: ${modelId}`
    );
    assertNonEmptyString(
      modelRaw.name,
      `Model missing canonical identity: ${modelId}`
    );
    if (modelId !== `${modelRaw.module}:${modelRaw.name}`) {
      throw new Error(`Model identity contradicts key: ${modelId}`);
    }
  }

  for (const [endpointId, endpointRaw] of Object.entries(raw.endpoints)) {
    if (!isObject(endpointRaw))
      throw new Error(`Invalid endpoint payload: ${endpointId}`);
    const endpoint = endpointRaw as Record<string, unknown>;
    assertNonEmptyString(endpoint.id, `Endpoint missing id: ${endpointId}`);
    if (endpoint.id !== endpointId) {
      throw new Error(`Endpoint identity contradicts key: ${endpointId}`);
    }
    if (!HTTP_METHODS.has(String(endpoint.method || '').toUpperCase())) {
      throw new Error(`Endpoint has invalid method: ${endpointId}`);
    }
    assertNonEmptyString(endpoint.path, `Endpoint missing path: ${endpointId}`);
    assertStringArray(
      endpoint.path_params,
      `Endpoint missing or invalid path_params: ${endpointId}`
    );
    assertStringArray(
      endpoint.query_params,
      `Endpoint missing or invalid query_params: ${endpointId}`
    );
    if (
      Object.prototype.hasOwnProperty.call(endpoint, 'required_query_params')
    ) {
      assertStringArray(
        endpoint.required_query_params,
        `Endpoint has invalid required_query_params: ${endpointId}`
      );
      if (
        (endpoint.required_query_params as string[]).some(
          (name) => !(endpoint.query_params as string[]).includes(name)
        )
      ) {
        throw new Error(
          `Endpoint required_query_params references unknown query parameter: ${endpointId}`
        );
      }
    }
    if (typeof endpoint.request_required !== 'boolean') {
      throw new Error(`Endpoint missing request_required: ${endpointId}`);
    }
    if (!RESPONSE_TRANSPORTS.has(String(endpoint.response_transport))) {
      throw new Error(
        `Endpoint missing or invalid response_transport: ${endpointId}`
      );
    }
    if (!Object.prototype.hasOwnProperty.call(endpoint, 'stream_item_schema')) {
      throw new Error(`Endpoint missing stream_item_schema: ${endpointId}`);
    }
    if (
      (endpoint.method === 'WEBSOCKET') !==
      (endpoint.response_transport === 'websocket')
    ) {
      throw new Error(
        `Endpoint WebSocket transport/method mismatch: ${endpointId}`
      );
    }
    if (
      endpoint.method === 'WEBSOCKET' &&
      (endpoint.request_required ||
        endpoint.request_schema !== null ||
        endpoint.success_status !== null)
    ) {
      throw new Error(
        `WebSocket endpoint has HTTP response/body metadata: ${endpointId}`
      );
    }
    assertExclusiveTransportOwnership(endpointId, endpoint);
    if (!Array.isArray(endpoint.related_methods)) {
      throw new Error(`Endpoint missing related_methods: ${endpointId}`);
    }
    if (!isObject(endpoint.options)) {
      throw new Error(`Endpoint missing options: ${endpointId}`);
    }
    if (Object.prototype.hasOwnProperty.call(endpoint.options, 'autostart')) {
      const autostart = endpoint.options.autostart;
      if (
        !Array.isArray(autostart) ||
        autostart.length === 0 ||
        autostart.some(
          (service) =>
            typeof service !== 'string' ||
            service.trim() !== service ||
            !service
        ) ||
        new Set(autostart).size !== autostart.length
      ) {
        throw new Error(`Endpoint has invalid autostart: ${endpointId}`);
      }
      if (
        !['root', 'application', 'tenant', 'workspace', 'principal'].includes(
          String(endpoint.options.autostart_scope)
        )
      ) {
        throw new Error(`Endpoint has invalid autostart_scope: ${endpointId}`);
      }
    }
    if (Object.prototype.hasOwnProperty.call(endpoint.options, 'idempotency')) {
      const idempotency = endpoint.options.idempotency;
      if (!isObject(idempotency) || idempotency.enabled !== true) {
        throw new Error(`Endpoint has invalid idempotency: ${endpointId}`);
      }
      if (
        !['root', 'application', 'tenant', 'workspace', 'principal'].includes(
          String(idempotency.scope)
        )
      ) {
        throw new Error(
          `Endpoint has invalid idempotency scope: ${endpointId}`
        );
      }
      if (
        Object.prototype.hasOwnProperty.call(idempotency, 'ttl_seconds') &&
        (typeof idempotency.ttl_seconds !== 'number' ||
          !Number.isFinite(idempotency.ttl_seconds) ||
          idempotency.ttl_seconds <= 0)
      ) {
        throw new Error(
          `Endpoint has invalid idempotency ttl_seconds: ${endpointId}`
        );
      }
    }
    const streaming = endpoint.response_transport === 'sse';
    if (
      Object.prototype.hasOwnProperty.call(endpoint.options, 'idempotency') &&
      !['POST', 'PUT', 'PATCH', 'DELETE'].includes(String(endpoint.method))
    ) {
      throw new Error(
        `Endpoint idempotency requires a mutation method: ${endpointId}`
      );
    }
    if (
      streaming &&
      Object.prototype.hasOwnProperty.call(endpoint.options, 'idempotency')
    ) {
      throw new Error(
        `Streaming endpoint cannot enable idempotency: ${endpointId}`
      );
    }
    if (streaming !== (endpoint.options.stream === true)) {
      throw new Error(
        `Endpoint stream transport/options mismatch: ${endpointId}`
      );
    }
    if (streaming && !isObject(endpoint.stream_item_schema)) {
      throw new Error(
        `Streaming endpoint missing stream_item_schema: ${endpointId}`
      );
    }
    if (streaming && String(endpoint.success_status ?? '') === '204') {
      throw new Error(
        `Streaming endpoint cannot use success status 204: ${endpointId}`
      );
    }
    if (!streaming && endpoint.stream_item_schema !== null) {
      throw new Error(`Unary endpoint has stream_item_schema: ${endpointId}`);
    }
    if (!isObject(endpoint.error_contract)) {
      throw new Error(`Endpoint missing error_contract: ${endpointId}`);
    }
    for (const [errorCode, errorPayload] of Object.entries(
      endpoint.error_contract
    )) {
      if (
        !isObject(errorPayload) ||
        typeof errorPayload.description !== 'string'
      ) {
        throw new Error(
          `Endpoint error_contract entry missing description: ${endpointId}.${errorCode}`
        );
      }
    }
    const relatedMethods = endpoint.related_methods as unknown[];
    for (let idx = 0; idx < relatedMethods.length; idx += 1) {
      const related = relatedMethods[idx];
      if (!isObject(related)) {
        throw new Error(
          `Endpoint related method is invalid: ${endpointId}[${idx}]`
        );
      }
      assertNonEmptyString(
        related.model_id,
        `Endpoint related method missing model_id: ${endpointId}[${idx}]`
      );
      assertNonEmptyString(
        related.model_name,
        `Endpoint related method missing model_name: ${endpointId}[${idx}]`
      );
      assertNonEmptyString(
        related.export_name,
        `Endpoint related method missing export_name: ${endpointId}[${idx}]`
      );
      assertNonEmptyString(
        related.method_name,
        `Endpoint related method missing method_name: ${endpointId}[${idx}]`
      );
      if (!Object.prototype.hasOwnProperty.call(related, 'init_schema')) {
        throw new Error(
          `Endpoint related method missing init_schema: ${endpointId}[${idx}]`
        );
      }
      if (!Object.prototype.hasOwnProperty.call(related, 'result_schema')) {
        throw new Error(
          `Endpoint related method missing result_schema: ${endpointId}[${idx}]`
        );
      }
    }
  }

  const expectedExports = new Map<string, string>();
  for (const [stackId, stackRaw] of Object.entries(raw.stacks)) {
    if (!isObject(stackRaw) || !isObject(stackRaw.methods)) {
      throw new Error(`Invalid stack payload: ${stackId}`);
    }
    if (!Object.prototype.hasOwnProperty.call(raw.models, stackId)) {
      throw new Error(`Stack identity references unknown model: ${stackId}`);
    }
    assertNonEmptyString(
      stackRaw.export_name,
      `Stack missing export_name: ${stackId}`
    );
    assertNonEmptyString(
      stackRaw.model_name,
      `Stack missing model_name: ${stackId}`
    );
    assertNonEmptyString(stackRaw.module, `Stack missing module: ${stackId}`);
    assertNonEmptyString(
      stackRaw.primary_model_id,
      `Stack missing primary_model_id: ${stackId}`
    );
    assertStringArray(
      stackRaw.model_ids,
      `Stack missing model_ids: ${stackId}`
    );
    assertStringArray(
      stackRaw.constellation_ids,
      `Stack missing constellation_ids: ${stackId}`
    );
    assertStringArray(
      stackRaw.surface_ids,
      `Stack missing surface_ids: ${stackId}`
    );
    assertStringArray(
      stackRaw.endpoint_ids,
      `Stack missing endpoint_ids: ${stackId}`
    );

    const primaryModelId = stackRaw.primary_model_id as string;
    const modelIds = stackRaw.model_ids as string[];
    if (!isCanonicalIdentity(primaryModelId)) {
      throw new Error(`Stack has invalid primary_model_id: ${stackId}`);
    }
    if (!Object.prototype.hasOwnProperty.call(raw.models, primaryModelId)) {
      throw new Error(
        `Stack primary_model_id references unknown model: ${stackId}`
      );
    }
    if (!modelIds.includes(primaryModelId)) {
      throw new Error(
        `Stack primary_model_id is not included in model_ids: ${stackId}`
      );
    }
    assertUniqueStrings(
      modelIds,
      `Stack model_ids contains duplicates: ${stackId}`
    );
    if (
      modelIds.some(
        (modelId) => !Object.prototype.hasOwnProperty.call(raw.models, modelId)
      )
    ) {
      throw new Error(`Stack references unknown model: ${stackId}`);
    }
    for (const field of ['constellation_ids', 'surface_ids'] as const) {
      const identities = stackRaw[field] as string[];
      assertUniqueStrings(identities, `Stack has invalid ${field}: ${stackId}`);
      if (!identities.every(isCanonicalIdentity)) {
        throw new Error(`Stack has invalid ${field}: ${stackId}`);
      }
    }

    const exportName = stackRaw.export_name as string;
    if (expectedExports.has(exportName)) {
      throw new Error(`Duplicate stack export_name: ${exportName}`);
    }
    expectedExports.set(exportName, stackId);

    const methodEndpointIds: string[] = [];
    for (const [methodName, methodRaw] of Object.entries(stackRaw.methods)) {
      if (!isObject(methodRaw)) {
        throw new Error(
          `Invalid stack method payload: ${stackId}.${methodName}`
        );
      }
      const endpointId = String(methodRaw.endpoint_id || '');
      const endpoint = raw.endpoints[endpointId];
      if (!endpointId || !isObject(endpoint)) {
        throw new Error(
          `Stack method references unknown endpoint: ${stackId}.${methodName}`
        );
      }
      methodEndpointIds.push(endpointId);
      assertStringArray(
        methodRaw.path_params,
        `Stack method missing or invalid path_params: ${stackId}.${methodName}`
      );
      assertStringArray(
        methodRaw.query_params,
        `Stack method missing or invalid query_params: ${stackId}.${methodName}`
      );
      if (typeof methodRaw.has_body !== 'boolean') {
        throw new Error(
          `Stack method missing has_body: ${stackId}.${methodName}`
        );
      }

      const matchesEndpoint =
        String(methodRaw.http_method || '').toUpperCase() ===
          String(endpoint.method || '').toUpperCase() &&
        methodRaw.path === endpoint.path &&
        stringArraysEqual(methodRaw.path_params, endpoint.path_params) &&
        stringArraysEqual(methodRaw.query_params, endpoint.query_params) &&
        methodRaw.has_body ===
          hasBody(endpoint as unknown as StackemicEndpointArtifactV3);
      if (!matchesEndpoint) {
        throw new Error(
          `Stack method transport metadata does not match endpoint: ${stackId}.${methodName}`
        );
      }
    }
    const endpointIds = stackRaw.endpoint_ids as string[];
    const exactEndpointIds =
      endpointIds.length === methodEndpointIds.length &&
      new Set(endpointIds).size === endpointIds.length &&
      endpointIds.every((endpointId) => methodEndpointIds.includes(endpointId));
    if (!exactEndpointIds) {
      throw new Error(`Stack endpoint_ids do not match methods: ${stackId}`);
    }
  }

  const exportsMap = raw.exports as Record<string, unknown>;
  const stacksMap = raw.stacks as Record<string, Record<string, unknown>>;
  for (const [exportName, stackIdRaw] of Object.entries(exportsMap)) {
    assertNonEmptyString(exportName, `Invalid export name: ${exportName}`);
    if (
      typeof stackIdRaw !== 'string' ||
      !Object.prototype.hasOwnProperty.call(stacksMap, stackIdRaw)
    ) {
      throw new Error(`Export references unknown stack: ${exportName}`);
    }
    if (stacksMap[stackIdRaw].export_name !== exportName) {
      throw new Error(
        `Export name contradicts stack export_name: ${exportName}`
      );
    }
  }
  if (
    Object.keys(exportsMap).length !== expectedExports.size ||
    Array.from(expectedExports).some(
      ([exportName, stackId]) => exportsMap[exportName] !== stackId
    )
  ) {
    throw new Error('Exports do not exactly match stack identities');
  }
  ancestors.delete(raw);
}

const PEER_ROUTE_KINDS = new Set(['call', 'stream', 'websocket']);

function validatePeerRoutes(raw: Record<string, unknown>): void {
  const routes = raw.peer_routes;
  if (routes === undefined) return;
  if (!isObject(routes)) throw new Error('Invalid peer_routes');
  const endpoints = isObject(raw.endpoints) ? raw.endpoints : {};
  for (const [routeId, entry] of Object.entries(routes)) {
    assertNonEmptyString(routeId, 'Invalid peer route id');
    if (!isObject(entry)) throw new Error(`Invalid peer route: ${routeId}`);
    const keys = Object.keys(entry).sort();
    if (keys.length !== 2 || keys[0] !== 'endpoint_id' || keys[1] !== 'kind') {
      throw new Error(`Invalid peer route fields: ${routeId}`);
    }
    if (typeof entry.kind !== 'string' || !PEER_ROUTE_KINDS.has(entry.kind)) {
      throw new Error(`Invalid peer route kind: ${routeId}`);
    }
    if (
      typeof entry.endpoint_id !== 'string' ||
      !entry.endpoint_id ||
      !(entry.endpoint_id in endpoints)
    ) {
      throw new Error(`Peer route has an unknown endpoint: ${routeId}`);
    }
  }
}

function validateClientSurfaces(raw: Record<string, unknown>): void {
  const surfaces = raw.client_surfaces;
  if (surfaces === undefined) return;
  if (!isObject(surfaces)) throw new Error('Invalid client_surfaces');
  assertJsonObject(surfaces, 'client_surfaces', new Set<object>());
  for (const [name, value] of Object.entries(surfaces)) {
    assertNonEmptyString(name, 'Invalid client surface name');
    if (
      !isObject(value) ||
      typeof value.version !== 'number' ||
      !Number.isInteger(value.version) ||
      value.version < 1
    ) {
      throw new Error(`Invalid client surface envelope: ${name}`);
    }
  }
}

function assertJsonObject(
  value: Record<string, unknown>,
  label: string,
  ancestors: Set<object>
): void {
  if (ancestors.has(value)) throw new Error(`Cyclic JSON value: ${label}`);
  const prototype = Object.getPrototypeOf(value);
  if (prototype !== Object.prototype && prototype !== null) {
    throw new Error(`Invalid JSON value: ${label}`);
  }
  ancestors.add(value);
  for (const [key, entry] of Object.entries(value)) {
    if (
      entry === null ||
      typeof entry === 'string' ||
      typeof entry === 'boolean'
    )
      continue;
    if (typeof entry === 'number') {
      if (!Number.isFinite(entry))
        throw new Error(`Invalid JSON value: ${label}.${key}`);
      continue;
    }
    if (Array.isArray(entry)) {
      for (const [index, item] of entry.entries()) {
        if (item && typeof item === 'object' && !Array.isArray(item)) {
          assertJsonObject(
            item as Record<string, unknown>,
            `${label}.${key}[${index}]`,
            ancestors
          );
        } else if (item && typeof item === 'object') {
          assertJsonArray(item, `${label}.${key}[${index}]`, ancestors);
        } else if (
          item !== null &&
          typeof item !== 'string' &&
          typeof item !== 'boolean' &&
          typeof item !== 'number'
        ) {
          throw new Error(`Invalid JSON value: ${label}.${key}[${index}]`);
        } else if (typeof item === 'number' && !Number.isFinite(item)) {
          throw new Error(`Invalid JSON value: ${label}.${key}[${index}]`);
        }
      }
      continue;
    }
    if (typeof entry === 'object') {
      assertJsonObject(
        entry as Record<string, unknown>,
        `${label}.${key}`,
        ancestors
      );
      continue;
    }
    throw new Error(`Invalid JSON value: ${label}.${key}`);
  }
  ancestors.delete(value);
}

function assertJsonArray(
  value: readonly unknown[],
  label: string,
  ancestors: Set<object>
): void {
  if (ancestors.has(value)) throw new Error(`Cyclic JSON value: ${label}`);
  ancestors.add(value);
  for (const [index, entry] of value.entries()) {
    if (
      entry === null ||
      typeof entry === 'string' ||
      typeof entry === 'boolean'
    )
      continue;
    if (typeof entry === 'number') {
      if (!Number.isFinite(entry))
        throw new Error(`Invalid JSON value: ${label}[${index}]`);
      continue;
    }
    if (Array.isArray(entry)) {
      assertJsonArray(entry, `${label}[${index}]`, ancestors);
    } else if (typeof entry === 'object') {
      assertJsonObject(
        entry as Record<string, unknown>,
        `${label}[${index}]`,
        ancestors
      );
    } else {
      throw new Error(`Invalid JSON value: ${label}[${index}]`);
    }
  }
  ancestors.delete(value);
}

export function toRuntimeEndpointMap(
  artifact: StackemicClientArtifacts
): StackemicEndpointMap {
  const out: StackemicEndpointMap = {};
  for (const [endpointId, endpoint] of Object.entries(
    artifact.endpoints || {}
  )) {
    out[endpointId] = toRuntimeEndpointSpec(endpoint);
  }
  return out;
}
