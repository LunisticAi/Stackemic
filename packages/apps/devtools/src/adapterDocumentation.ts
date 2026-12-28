export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue }
export type JsonSchema = { [key: string]: JsonValue } | boolean

export interface AdapterPackageRequirement {
  distribution: string
  version_specifier: string
}

export interface AdapterRequirement {
  id: string
  kind: 'package' | 'configuration' | 'capability' | 'transport' | 'plugin'
  title: string
  description: string
  required: boolean
  status: 'satisfied' | 'missing' | 'disabled' | 'unknown'
  evidence: string | null
  remediation: string | null
  plugin_ids: string[]
}

export interface AdapterTransport {
  kind: 'http' | 'websocket' | 'streamable-http' | 'sse' | 'stdio' | 'in-process' | 'cli' | 'browser'
  path: string | null
  url_template: string | null
  command_template: string | null
}

export interface AdapterSurface {
  id: string
  name: string
  interface: string
  description: string
  status: 'configured' | 'disabled'
  transports: AdapterTransport[]
  requirements: AdapterRequirement[]
  entity_ids: string[]
}

export interface AdapterExample {
  title: string
  language: string
  code: string
  placeholders: string[]
}

export type AdapterEntityKind =
  | 'http.operation'
  | 'websocket.channel'
  | 'mcp.tool'
  | 'mcp.resource'
  | 'mcp.resource-template'
  | 'mcp.prompt'
  | 'cli.command'
  | 'openapi.document'
  | 'webmcp.tool'

export interface AdapterEntity {
  id: string
  surface_id: string
  route_id: string | null
  kind: AdapterEntityKind
  origin: 'endpoint' | 'infrastructure' | 'native-local'
  name: string
  title: string | null
  description: string
  enabled: boolean
  requirements: AdapterRequirement[]
  input_schema: JsonSchema | null
  output_schema: JsonSchema | null
  schema_source: 'native' | 'core' | 'none'
  native_contract: Record<string, JsonValue>
  examples: AdapterExample[]
}

export interface AdapterDocument {
  version: 1
  output_name: string
  adapter_name: string
  title: string
  description: string
  status: 'configured' | 'unconfigured'
  catalog_scope: 'managed'
  packages: AdapterPackageRequirement[]
  requirements: AdapterRequirement[]
  surfaces: AdapterSurface[]
  entities: AdapterEntity[]
}

const entityKinds: AdapterEntityKind[] = [
  'http.operation', 'websocket.channel', 'mcp.tool', 'mcp.resource', 'mcp.resource-template',
  'mcp.prompt', 'cli.command', 'openapi.document', 'webmcp.tool',
]
const requirementKinds = ['package', 'configuration', 'capability', 'transport', 'plugin'] as const
const requirementStatuses = ['satisfied', 'missing', 'disabled', 'unknown'] as const
const transportKinds = ['http', 'websocket', 'streamable-http', 'sse', 'stdio', 'in-process', 'cli', 'browser'] as const

function record(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false
  const prototype: unknown = Object.getPrototypeOf(value)
  if (prototype !== Object.prototype && prototype !== null) return false
  return Reflect.ownKeys(value).every((key) => typeof key === 'string')
}

function fail(path: string, detail: string): never {
  throw new Error(`Invalid adapter documentation at ${path}: ${detail}`)
}

function exactFields(value: Record<string, unknown>, fields: readonly string[], path: string): void {
  const expected = new Set(fields)
  if (Object.keys(value).length !== expected.size || Object.keys(value).some((key) => !expected.has(key))) {
    fail(path, 'missing or unknown fields')
  }
}

function string(value: unknown, path: string, nullable?: false): asserts value is string
function string(value: unknown, path: string, nullable: boolean): asserts value is string | null
function string(value: unknown, path: string, nullable = false): asserts value is string | null {
  if (typeof value !== 'string' && !(nullable && value === null)) fail(path, 'expected string')
}

function strings(value: unknown, path: string, unique = true): asserts value is string[] {
  if (!Array.isArray(value) || value.some((entry) => typeof entry !== 'string')) fail(path, 'expected string array')
  if (unique && new Set(value).size !== value.length) fail(path, 'duplicate reference')
}

function json(value: unknown, path: string, active = new Set<object>()): asserts value is JsonValue {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) fail(path, 'expected finite JSON number')
    return
  }
  if (Array.isArray(value)) {
    if (active.has(value)) fail(path, 'cyclic JSON value')
    active.add(value)
    value.forEach((entry, index) => json(entry, `${path}[${index}]`, active))
    active.delete(value)
    return
  }
  if (record(value)) {
    if (active.has(value)) fail(path, 'cyclic JSON value')
    active.add(value)
    for (const [key, entry] of Object.entries(value)) json(entry, `${path}.${key}`, active)
    active.delete(value)
    return
  }
  fail(path, 'expected JSON value')
}

function tupleId(parts: string[]): string {
  return JSON.stringify(parts)
}

function validateRequirements(value: unknown, path: string, pluginIds: Set<string>): asserts value is AdapterRequirement[] {
  if (!Array.isArray(value)) fail(path, 'expected requirements array')
  const ids = new Set<string>()
  value.forEach((raw, index) => {
    const at = `${path}[${index}]`
    if (!record(raw)) fail(at, 'expected requirement object')
    exactFields(raw, ['id', 'kind', 'title', 'description', 'required', 'status', 'evidence', 'remediation', 'plugin_ids'], at)
    for (const field of ['id', 'title', 'description']) string(raw[field], `${at}.${field}`)
    if (ids.has(raw.id as string)) fail(at, 'duplicate requirement identity')
    ids.add(raw.id as string)
    if (!requirementKinds.includes(raw.kind as typeof requirementKinds[number])) fail(`${at}.kind`, 'unsupported requirement kind')
    if (!requirementStatuses.includes(raw.status as typeof requirementStatuses[number])) fail(`${at}.status`, 'unsupported requirement status')
    if (typeof raw.required !== 'boolean') fail(`${at}.required`, 'expected boolean')
    string(raw.evidence, `${at}.evidence`, true)
    string(raw.remediation, `${at}.remediation`, true)
    strings(raw.plugin_ids, `${at}.plugin_ids`)
    for (const pluginId of raw.plugin_ids) if (!pluginIds.has(pluginId)) fail(`${at}.plugin_ids`, 'unknown plugin reference')
  })
}

function nativeIdentity(entity: Record<string, unknown>, path: string, routeEndpoints: Record<string, string>): string {
  const kind = entity.kind as AdapterEntityKind
  const native = entity.native_contract
  if (!record(native)) fail(path, 'expected native contract object')
  const required: Record<AdapterEntityKind, string[]> = {
    'http.operation': ['method', 'path', 'operation', 'components'],
    'websocket.channel': ['path', 'direction', 'route'],
    'mcp.tool': ['name', 'inputSchema'],
    'mcp.resource': ['name', 'uri'],
    'mcp.resource-template': ['name', 'uriTemplate'],
    'mcp.prompt': ['name'],
    'cli.command': ['path', 'help', 'parameters', 'output_format'],
    'openapi.document': ['document_path', 'dashboard_path', 'title', 'target_base_url'],
    'webmcp.tool': ['name', 'endpoint_id', 'title', 'description'],
  }
  for (const field of required[kind]) if (!(field in native)) fail(`${path}.${field}`, 'missing native contract field')
  json(native, path)
  if (kind === 'http.operation') {
    string(native.method, `${path}.method`); string(native.path, `${path}.path`)
    if (!record(native.operation) || !record(native.components)) fail(path, 'invalid HTTP operation contract')
    return `${native.method} ${native.path}`
  }
  if (kind === 'websocket.channel') {
    string(native.path, `${path}.path`)
    if (native.direction !== 'bidirectional' || !record(native.route)) fail(path, 'invalid WebSocket contract')
    return native.path
  }
  if (kind === 'cli.command') {
    strings(native.path, `${path}.path`, false)
    for (const field of ['help', 'output_format']) {
      if (!(native[field] === null || typeof native[field] === 'string')) fail(`${path}.${field}`, 'expected nullable string')
    }
    if (!Array.isArray(native.parameters)) fail(`${path}.parameters`, 'expected parameter array')
    native.parameters.forEach((parameter, index) => {
      const at = `${path}.parameters[${index}]`
      if (!record(parameter)) fail(at, 'expected CLI parameter object')
      exactFields(parameter, ['name', 'kind', 'opts', 'secondary_opts', 'required', 'nargs', 'multiple', 'is_flag', 'type', 'choices', 'default', 'default_is_dynamic', 'help'], at)
      string(parameter.name, `${at}.name`); string(parameter.type, `${at}.type`)
      if (parameter.kind !== 'argument' && parameter.kind !== 'option') fail(`${at}.kind`, 'invalid CLI parameter kind')
      strings(parameter.opts, `${at}.opts`); strings(parameter.secondary_opts, `${at}.secondary_opts`)
      for (const field of ['required', 'multiple', 'is_flag', 'default_is_dynamic']) {
        if (typeof parameter[field] !== 'boolean') fail(`${at}.${field}`, 'expected boolean')
      }
      if (typeof parameter.nargs !== 'number' || !Number.isInteger(parameter.nargs)) fail(`${at}.nargs`, 'expected integer')
      if (parameter.choices !== null && !Array.isArray(parameter.choices)) fail(`${at}.choices`, 'expected array or null')
      if (!(parameter.help === null || typeof parameter.help === 'string')) fail(`${at}.help`, 'expected nullable string')
      json(parameter.default, `${at}.default`)
      if (parameter.default_is_dynamic && parameter.default !== null) fail(`${at}.default`, 'dynamic default must be null')
    })
    return tupleId(native.path)
  }
  if (kind === 'openapi.document') {
    for (const field of required[kind]) string(native[field], `${path}.${field}`, field === 'target_base_url')
    return native.document_path as string
  }
  string(native.name, `${path}.name`)
  if (kind === 'mcp.tool' && typeof native.inputSchema !== 'boolean' && !record(native.inputSchema)) {
    fail(`${path}.inputSchema`, 'invalid MCP input schema')
  }
  if (kind === 'mcp.tool' && 'outputSchema' in native
    && typeof native.outputSchema !== 'boolean' && !record(native.outputSchema)) {
    fail(`${path}.outputSchema`, 'invalid MCP output schema')
  }
  if (kind === 'mcp.resource') string(native.uri, `${path}.uri`)
  if (kind === 'mcp.resource-template') string(native.uriTemplate, `${path}.uriTemplate`)
  if (kind === 'webmcp.tool') {
    string(native.endpoint_id, `${path}.endpoint_id`); string(native.title, `${path}.title`, true); string(native.description, `${path}.description`)
    if (routeEndpoints[entity.route_id as string] !== native.endpoint_id) fail(path, 'tool endpoint does not match route')
  }
  if (kind === 'mcp.prompt' && native.arguments !== undefined) {
    if (!Array.isArray(native.arguments)) fail(`${path}.arguments`, 'invalid MCP prompt arguments')
    native.arguments.forEach((argument, index) => {
      const at = `${path}.arguments[${index}]`
      if (!record(argument)) fail(at, 'expected MCP prompt argument')
      string(argument.name, `${at}.name`)
      if ('required' in argument && typeof argument.required !== 'boolean') fail(`${at}.required`, 'expected boolean')
    })
  }
  return kind === 'mcp.resource' ? native.uri as string : kind === 'mcp.resource-template' ? native.uriTemplate as string : native.name
}

export function adapterDocumentationId(...parts: string[]): string {
  return tupleId(parts)
}

export function assertAdapterDocument(
  raw: unknown,
  outputName: string,
  adapterName: string,
  routeEndpointIds: Record<string, string>,
  pluginIds: Set<string>,
): asserts raw is AdapterDocument {
  json(raw, '$')
  if (!record(raw)) fail('$', 'expected document object')
  exactFields(raw, ['version', 'output_name', 'adapter_name', 'title', 'description', 'status', 'catalog_scope', 'packages', 'requirements', 'surfaces', 'entities'], '$')
  if (raw.version !== 1) fail('$.version', 'unsupported document version')
  for (const field of ['output_name', 'adapter_name', 'title', 'description']) string(raw[field], `$.${field}`)
  if (raw.output_name !== outputName || raw.adapter_name !== adapterName) fail('$', 'document ownership differs from output')
  if (raw.status !== 'configured' && raw.status !== 'unconfigured') fail('$.status', 'invalid status')
  if (raw.catalog_scope !== 'managed') fail('$.catalog_scope', 'unsupported catalog scope')
  if (!Array.isArray(raw.packages)) fail('$.packages', 'expected package array')
  const distributions = new Set<string>()
  raw.packages.forEach((item, index) => {
    const at = `$.packages[${index}]`
    if (!record(item)) fail(at, 'expected package object')
    exactFields(item, ['distribution', 'version_specifier'], at)
    string(item.distribution, `${at}.distribution`); string(item.version_specifier, `${at}.version_specifier`)
    if (distributions.has(item.distribution)) fail(at, 'duplicate package requirement')
    distributions.add(item.distribution)
  })
  validateRequirements(raw.requirements, '$.requirements', pluginIds)
  if (!Array.isArray(raw.surfaces) || !Array.isArray(raw.entities)) fail('$', 'expected surfaces and entities arrays')
  const surfaces = new Map<string, Record<string, unknown>>()
  raw.surfaces.forEach((item, index) => {
    const at = `$.surfaces[${index}]`
    if (!record(item)) fail(at, 'expected surface object')
    exactFields(item, ['id', 'name', 'interface', 'description', 'status', 'transports', 'requirements', 'entity_ids'], at)
    for (const field of ['id', 'name', 'interface', 'description']) string(item[field], `${at}.${field}`)
    if (item.id !== tupleId([outputName, item.name as string]) || surfaces.has(item.id)) fail(at, 'invalid or duplicate surface identity')
    surfaces.set(item.id, item)
    if (item.status !== 'configured' && item.status !== 'disabled') fail(`${at}.status`, 'invalid surface status')
    validateRequirements(item.requirements, `${at}.requirements`, pluginIds)
    strings(item.entity_ids, `${at}.entity_ids`)
    if (!Array.isArray(item.transports)) fail(`${at}.transports`, 'expected transports array')
    item.transports.forEach((transport, transportIndex) => {
      const tp = `${at}.transports[${transportIndex}]`
      if (!record(transport)) fail(tp, 'expected transport object')
      exactFields(transport, ['kind', 'path', 'url_template', 'command_template'], tp)
      if (!transportKinds.includes(transport.kind as typeof transportKinds[number])) fail(`${tp}.kind`, 'unsupported transport kind')
      for (const field of ['path', 'url_template', 'command_template']) string(transport[field], `${tp}.${field}`, true)
    })
  })
  const entities = new Map<string, Record<string, unknown>>()
  raw.entities.forEach((item, index) => {
    const at = `$.entities[${index}]`
    if (!record(item)) fail(at, 'expected entity object')
    exactFields(item, ['id', 'surface_id', 'route_id', 'kind', 'origin', 'name', 'title', 'description', 'enabled', 'requirements', 'input_schema', 'output_schema', 'schema_source', 'native_contract', 'examples'], at)
    for (const field of ['id', 'surface_id', 'name', 'description']) string(item[field], `${at}.${field}`)
    string(item.route_id, `${at}.route_id`, true); string(item.title, `${at}.title`, true)
    if (!entityKinds.includes(item.kind as AdapterEntityKind)) fail(`${at}.kind`, 'unsupported entity kind')
    if (!['endpoint', 'infrastructure', 'native-local'].includes(item.origin as string)) fail(`${at}.origin`, 'unsupported entity origin')
    if ((item.origin === 'endpoint') !== (typeof item.route_id === 'string')) fail(at, 'route ownership does not match origin')
    if (typeof item.route_id === 'string' && !(item.route_id in routeEndpointIds)) fail(`${at}.route_id`, 'unknown route reference')
    if (typeof item.enabled !== 'boolean') fail(`${at}.enabled`, 'expected boolean')
    validateRequirements(item.requirements, `${at}.requirements`, pluginIds)
    if (!['native', 'core', 'none'].includes(item.schema_source as string)) fail(`${at}.schema_source`, 'invalid schema source')
    for (const field of ['input_schema', 'output_schema']) {
      const schema = item[field]
      if (schema !== null && typeof schema !== 'boolean' && !record(schema)) fail(`${at}.${field}`, 'expected object, boolean, or null schema')
    }
    if (!Array.isArray(item.examples)) fail(`${at}.examples`, 'expected examples array')
    item.examples.forEach((example, exampleIndex) => {
      const ep = `${at}.examples[${exampleIndex}]`
      if (!record(example)) fail(ep, 'expected example object')
      exactFields(example, ['title', 'language', 'code', 'placeholders'], ep)
      for (const field of ['title', 'language', 'code']) string(example[field], `${ep}.${field}`)
      strings(example.placeholders, `${ep}.placeholders`)
    })
    const identity = nativeIdentity(item, `${at}.native_contract`, routeEndpointIds)
    const surface = surfaces.get(item.surface_id as string)
    if (!surface) fail(`${at}.surface_id`, 'unknown surface reference')
    const expectedId = tupleId([outputName, surface.name as string, item.kind as string, identity])
    if (item.id !== expectedId || entities.has(item.id)) fail(at, 'invalid or duplicate entity identity')
    entities.set(item.id, item)
  })
  for (const [surfaceId, surface] of surfaces) {
    const owned = [...entities.values()].filter((entity) => entity.surface_id === surfaceId).map((entity) => entity.id as string).sort()
    if (JSON.stringify([...surface.entity_ids as string[]].sort()) !== JSON.stringify(owned)) fail('$.surfaces', 'surface entity references do not match ownership')
  }
  if (raw.status === 'unconfigured' && (surfaces.size || entities.size)) fail('$.status', 'unconfigured output cannot contain surfaces or entities')
}
