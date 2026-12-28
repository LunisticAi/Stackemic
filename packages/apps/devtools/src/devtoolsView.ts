import type { StackemicClientArtifacts } from '@lunisticai/stackemic/browser'
import { adapterDocumentationId, assertAdapterDocument, type AdapterDocument, type AdapterEntity } from './adapterDocumentation'

export interface DevtoolsAdapterExposure {
  route_id: string
  output_name: string
  adapter_name: string
  surface_name: string
  transport: 'http' | 'websocket' | 'mcp' | 'server' | 'browser'
  visible: boolean
  kind: string | null
  name: string | null
  tags: string[]
  description: string | null
  metadata: Record<string, unknown> & { documentation_entity_id?: string | null }
}

export interface DevtoolsAdapterOutput {
  output_name: string
  adapter_name: string
  kind: string | null
  is_primary: boolean
  route_count: number
  visible_route_count: number
  exposure_count: number
  entity_count: number
  visible_entity_count: number
  transports: string[]
  metadata: Record<string, unknown>
}

export interface DevtoolsPluginScope {
  kind: 'app' | 'stack'
  id: string
  name: string
  stack_name: string | null
}

export interface DevtoolsPluginRequirement {
  kind: string
  name: string
  required: boolean
  reason: string
}

export interface DevtoolsPluginApplication {
  id: string
  name: string
  class_name: string
  module: string
  source: 'default' | 'explicit'
  scope: DevtoolsPluginScope
  contribution_kinds: string[]
  adapter_extensions: Record<string, unknown>
  options: Record<string, unknown>
  requirements: DevtoolsPluginRequirement[]
}

export type DevtoolsPluginStateStatus =
  | 'installed'
  | 'selected'
  | 'disabled'
  | 'configuration-required'
  | 'ready'
  | 'failed'

export interface DevtoolsPluginState {
  identity: string
  scope: DevtoolsPluginScope
  status: DevtoolsPluginStateStatus
  source: 'installed' | 'explicit' | 'disabled'
  distribution: string | null
  entry_point: string | null
  reason: string
  plugin: string | null
}

export interface DevtoolsPluginDiagnostic {
  code: string
  plugin: string
  scope: string
  status: string
  reason: string
  locations: string[]
  behavior: string
  remedy: string
}

export interface DevtoolsEndpoint {
  id: string
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'WEBSOCKET'
  path: string
  summary: string | null
  description: string | null
  tags: string[]
  request_schema_resolved: unknown
  response_schema_resolved: unknown
  stack_id: string
  method_name: string
  model_id: string | null
  source_model_id?: string | null
  adapter_exposure: Record<string, DevtoolsAdapterExposure[]>
  adapter_entity_ids: Record<string, string[]>
  autostart?: string[]
  snippets: {
    javascript: string
    python: string
  }
}

export interface DevtoolsModelField {
  name: string
  type: string
  required: boolean
  default: unknown
  constraints: Record<string, unknown>
}

export interface DevtoolsModelIndex {
  name: string
  fields: string[]
  unique: boolean
}

export interface DevtoolsModelRouteDoc {
  summary: string
  description: string
}

export interface DevtoolsModelRoute {
  http_method: string
  route: string
  path: string
  openapi_path: string
  doc: DevtoolsModelRouteDoc
  summary: string | null
  is_async: boolean
  stream: boolean
  permissions: string[]
  rate_limit: string | null
  operation_id: string | null
  path_params: string[]
  query_params: string[]
  has_body: boolean
  request_required: boolean
  success_status: string | null
}

export interface DevtoolsModelSchemaBinding {
  schema: string | null
  schema_type: string | null
}

export interface DevtoolsModel {
  id: string
  name: string
  summary: string | null
  description: string | null
  module: string
  table_name: string
  kind: string | null
  plugin_name: string | null
  fields: DevtoolsModelField[]
  indexes: DevtoolsModelIndex[]
  enums: Record<string, unknown>
  namespaces: Record<string, string>
  routes: Record<string, DevtoolsModelRoute>
  schemas: {
    input: Record<string, DevtoolsModelSchemaBinding>
    output: Record<string, DevtoolsModelSchemaBinding>
  }
  stack_ids: string[]
  endpoint_ids: string[]
}

export interface DevtoolsStack {
  id: string
  export_name: string
  summary: string | null
  description: string | null
  module: string
  kind: string
  method_count: number
  primary_model_id: string
  model_ids: string[]
  plugin_application_ids: string[]
  surface_ids: string[]
  endpoint_ids: string[]
  application_id?: string | null
}

export interface DevtoolsApplication {
  name: string
  mode: 'merge' | 'preserve'
  mount_path: string | null
  project_key: string
  runtime_status: string
}

export interface DevtoolsViewV5 {
  version: 5
  app_graph: Record<string, unknown>
  generated_at: string
  source_artifacts_version: StackemicClientArtifacts['version']
  primary_adapter_output: string
  adapters: Record<string, DevtoolsAdapterOutput>
  adapter_documents: Record<string, AdapterDocument>
  plugins: Record<string, DevtoolsPluginApplication>
  plugin_states: DevtoolsPluginState[]
  plugin_diagnostics: DevtoolsPluginDiagnostic[]
  applications?: Record<string, DevtoolsApplication>
  endpoints: Record<string, DevtoolsEndpoint>
  models: Record<string, DevtoolsModel>
  stacks: Record<string, DevtoolsStack>
  route_endpoint_ids: Record<string, string>
  endpoint_exposure: Record<string, Record<string, DevtoolsAdapterExposure[]>>
}

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function assertStringArray(value: unknown, error: string): asserts value is string[] {
  if (!Array.isArray(value) || value.some((item) => typeof item !== 'string')) {
    throw new Error(error)
  }
}

function assertExposure(value: unknown, owner: string, routeIds: Record<string, string>): asserts value is DevtoolsAdapterExposure {
  if (!isObject(value)) throw new Error(`Adapter exposure invalid: ${owner}`)
  if (typeof value.route_id !== 'string' || !value.route_id) throw new Error(`Adapter exposure route_id invalid: ${owner}`)
  for (const field of ['output_name', 'adapter_name', 'surface_name']) {
    if (typeof value[field] !== 'string' || !value[field]) throw new Error(`Adapter exposure ${field} invalid: ${owner}`)
  }
  if (!(value.route_id in routeIds)) throw new Error(`Adapter exposure route_id unknown: ${owner}`)
  if (!['http', 'websocket', 'mcp', 'server', 'browser'].includes(value.transport as string)) {
    throw new Error(`Adapter exposure transport invalid: ${owner}`)
  }
  if (typeof value.visible !== 'boolean') throw new Error(`Adapter exposure visible invalid: ${owner}`)
  for (const field of ['kind', 'name', 'description']) {
    if (!(value[field] === null || typeof value[field] === 'string')) throw new Error(`Adapter exposure ${field} invalid: ${owner}`)
  }
  assertStringArray(value.tags, `Adapter exposure tags invalid: ${owner}`)
  if (!isObject(value.metadata)) {
    throw new Error(`Adapter exposure documentation_entity_id invalid: ${owner}`)
  }
  const entityId = value.metadata.documentation_entity_id
  if ((entityId === undefined || entityId === null) ? value.visible : typeof entityId !== 'string' || !entityId) {
    throw new Error(`Adapter exposure documentation_entity_id invalid: ${owner}`)
  }
}

function expectedEntityContract(exposure: DevtoolsAdapterExposure): { kind: string; transport: string } | null {
  switch (exposure.kind) {
    case 'route': return { kind: 'http.operation', transport: 'http' }
    case 'websocket': return { kind: 'websocket.channel', transport: 'websocket' }
    case 'tool': return exposure.transport === 'browser'
      ? { kind: 'webmcp.tool', transport: 'browser' }
      : { kind: 'mcp.tool', transport: 'mcp' }
    case 'prompt': return { kind: 'mcp.prompt', transport: 'mcp' }
    case 'resource': return { kind: 'mcp.resource', transport: 'mcp' }
    case 'resource_template': return { kind: 'mcp.resource-template', transport: 'mcp' }
    case 'command': return { kind: 'cli.command', transport: 'server' }
    default: return null
  }
}

function assertNativeExposureIdentity(exposure: DevtoolsAdapterExposure, entity: AdapterEntity, owner: string): void {
  const native = entity.native_contract as Record<string, unknown>
  let expectedName: string | undefined
  if (entity.kind.startsWith('mcp.') || entity.kind === 'webmcp.tool') {
    if (typeof native.name === 'string') expectedName = native.name
  } else if (entity.kind === 'cli.command' && Array.isArray(native.path)
    && native.path.every((part) => typeof part === 'string')) {
    expectedName = native.path.join(' ')
  }
  if (expectedName !== undefined && exposure.name !== expectedName) {
    throw new Error(`Endpoint exposure native identity invalid: ${owner}`)
  }
  if (entity.kind === 'http.operation') {
    const method = exposure.metadata.http_method ?? exposure.metadata.method
    const path = exposure.metadata.path
    const methodText = typeof method === 'string' ? method : JSON.stringify(method)
    if (method !== undefined && method !== null
      && methodText.toUpperCase() !== String(native.method).toUpperCase()) {
      throw new Error(`Endpoint exposure native identity invalid: ${owner}`)
    }
    const pathText = typeof path === 'string' ? path : JSON.stringify(path)
    if (path !== undefined && path !== null && pathText !== String(native.path)) {
      throw new Error(`Endpoint exposure native identity invalid: ${owner}`)
    }
  }
}

function stableJson(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) => {
    if (!isObject(item)) return item
    return Object.fromEntries(Object.entries(item).sort(([left], [right]) => left.localeCompare(right)))
  })
}

function assertExposureGroupsMatch(
  endpointId: string,
  local: Record<string, unknown>,
  indexed: unknown,
): asserts indexed is Record<string, unknown> {
  if (!isObject(indexed)) throw new Error(`Endpoint exposure index invalid: ${endpointId}`)
  const localNames = Object.keys(local).sort()
  const indexedNames = Object.keys(indexed).sort()
  if (stableJson(localNames) !== stableJson(indexedNames)) {
    throw new Error(`Endpoint exposure index differs from endpoint: ${endpointId}`)
  }
  for (const outputName of localNames) {
    if (!Array.isArray(local[outputName]) || !Array.isArray(indexed[outputName])
      || stableJson(local[outputName]) !== stableJson(indexed[outputName])) {
      throw new Error(`Endpoint exposure index differs from endpoint: ${endpointId}.${outputName}`)
    }
  }
}

function assertUniqueExposures(exposures: DevtoolsAdapterExposure[], owner: string): void {
  const identities = exposures.map((exposure) => stableJson([
    exposure.route_id, exposure.surface_name, exposure.transport, exposure.kind, exposure.name,
  ]))
  if (new Set(identities).size !== identities.length) throw new Error(`Endpoint exposure has duplicates: ${owner}`)
}

export function assertDevtoolsViewV5(raw: unknown): asserts raw is DevtoolsViewV5 {
  if (!isObject(raw)) throw new Error('Invalid DevTools view payload.')
  if (raw.version !== 5) throw new Error(`Unsupported DevTools view version: ${String(raw.version)}`)
  if (!isObject(raw.app_graph)) throw new Error('Missing or invalid app configuration graph.')
  if (typeof raw.generated_at !== 'string' || !raw.generated_at.trim()) throw new Error('Missing generated_at')
  if (raw.source_artifacts_version !== 3) {
    throw new Error(`Unsupported source_artifacts_version: ${String(raw.source_artifacts_version)}`)
  }
  if (typeof raw.primary_adapter_output !== 'string' || !raw.primary_adapter_output.trim()) {
    throw new Error('Missing primary_adapter_output')
  }
  if (!isObject(raw.adapters)) throw new Error('Missing adapters')
  if (Object.prototype.hasOwnProperty.call(raw, 'adapter_docs') || Object.prototype.hasOwnProperty.call(raw, 'endpoint_adapter_docs')) {
    throw new Error('Legacy adapter documentation fields are not supported.')
  }
  if (!isObject(raw.adapter_documents)) throw new Error('Missing adapter_documents')
  if (!isObject(raw.plugins)) throw new Error('Missing plugins')
  if (!Array.isArray(raw.plugin_states)) throw new Error('Missing plugin_states')
  if (!Array.isArray(raw.plugin_diagnostics)) throw new Error('Missing plugin_diagnostics')
  if (raw.applications !== undefined && !isObject(raw.applications)) throw new Error('Invalid applications')
  if (!isObject(raw.endpoints)) throw new Error('Missing endpoints')
  if (!isObject(raw.models)) throw new Error('Missing models')
  if (!isObject(raw.stacks)) throw new Error('Missing stacks')
  if (!isObject(raw.route_endpoint_ids)) throw new Error('Missing route_endpoint_ids')
  if (!isObject(raw.endpoint_exposure)) throw new Error('Missing endpoint_exposure')
  const routeEndpointIds: Record<string, string> = {}
  for (const [routeId, endpointId] of Object.entries(raw.route_endpoint_ids)) {
    if (!routeId || typeof endpointId !== 'string' || !endpointId
      || !Object.prototype.hasOwnProperty.call(raw.endpoints, endpointId)) {
      throw new Error(`Invalid route_endpoint_ids entry: ${routeId}`)
    }
    routeEndpointIds[routeId] = endpointId
  }

  for (const [outputName, adapter] of Object.entries(raw.adapters)) {
    if (!isObject(adapter)) throw new Error(`Adapter payload invalid: ${outputName}`)
    if (typeof adapter.output_name !== 'string' || !adapter.output_name) {
      throw new Error(`Adapter missing output_name: ${outputName}`)
    }
    if (typeof adapter.adapter_name !== 'string' || !adapter.adapter_name) {
      throw new Error(`Adapter missing adapter_name: ${outputName}`)
    }
    if (typeof adapter.is_primary !== 'boolean') {
      throw new Error(`Adapter missing is_primary: ${outputName}`)
    }
    for (const field of ['route_count', 'visible_route_count', 'exposure_count', 'entity_count', 'visible_entity_count']) {
      if (!Number.isInteger(adapter[field]) || (adapter[field] as number) < 0) {
        throw new Error(`Adapter ${field} invalid: ${outputName}`)
      }
    }
    assertStringArray(adapter.transports, `Adapter transports invalid: ${outputName}`)
    if (!isObject(adapter.metadata)) {
      throw new Error(`Adapter metadata invalid: ${outputName}`)
    }
  }



  for (const [applicationId, plugin] of Object.entries(raw.plugins)) {
    if (!isObject(plugin)) throw new Error(`Plugin application payload invalid: ${applicationId}`)
    if (typeof plugin.id !== 'string' || !plugin.id) throw new Error(`Plugin application missing id: ${applicationId}`)
    if (typeof plugin.name !== 'string' || !plugin.name) throw new Error(`Plugin application missing name: ${applicationId}`)
    if (typeof plugin.class_name !== 'string' || !plugin.class_name) {
      throw new Error(`Plugin application missing class_name: ${applicationId}`)
    }
    if (typeof plugin.module !== 'string' || !plugin.module) {
      throw new Error(`Plugin application missing module: ${applicationId}`)
    }
    if (plugin.source !== 'default' && plugin.source !== 'explicit') {
      throw new Error(`Plugin application source invalid: ${applicationId}`)
    }
    if (!isObject(plugin.scope)) throw new Error(`Plugin application missing scope: ${applicationId}`)
    if (typeof plugin.scope.kind !== 'string' || !plugin.scope.kind) {
      throw new Error(`Plugin application scope.kind invalid: ${applicationId}`)
    }
    if (typeof plugin.scope.id !== 'string' || !plugin.scope.id) {
      throw new Error(`Plugin application scope.id invalid: ${applicationId}`)
    }
    if (typeof plugin.scope.name !== 'string' || !plugin.scope.name) {
      throw new Error(`Plugin application scope.name invalid: ${applicationId}`)
    }
    if (!(plugin.scope.stack_name === null || typeof plugin.scope.stack_name === 'string')) {
      throw new Error(`Plugin application scope.stack_name invalid: ${applicationId}`)
    }
    assertStringArray(plugin.contribution_kinds, `Plugin application contribution_kinds invalid: ${applicationId}`)
    if (!isObject(plugin.adapter_extensions)) {
      throw new Error(`Plugin application adapter_extensions invalid: ${applicationId}`)
    }
    if (!isObject(plugin.options)) {
      throw new Error(`Plugin application options invalid: ${applicationId}`)
    }
    if (!Array.isArray(plugin.requirements)) {
      throw new Error(`Plugin application requirements invalid: ${applicationId}`)
    }
    for (let index = 0; index < plugin.requirements.length; index += 1) {
      const requirement: unknown = plugin.requirements[index]
      if (!isObject(requirement)) {
        throw new Error(`Plugin application requirements[${index}] invalid: ${applicationId}`)
      }
      if (typeof requirement.kind !== 'string' || !requirement.kind.trim()) {
        throw new Error(`Plugin application requirements[${index}].kind invalid: ${applicationId}`)
      }
      if (typeof requirement.name !== 'string' || !requirement.name.trim()) {
        throw new Error(`Plugin application requirements[${index}].name invalid: ${applicationId}`)
      }
      if (typeof requirement.required !== 'boolean') {
        throw new Error(`Plugin application requirements[${index}].required invalid: ${applicationId}`)
      }
      if (typeof requirement.reason !== 'string') {
        throw new Error(`Plugin application requirements[${index}].reason invalid: ${applicationId}`)
      }
    }
  }

  const pluginIds = new Set<string>()
  for (const [pluginKey, plugin] of Object.entries(raw.plugins)) {
    pluginIds.add(pluginKey)
    if (isObject(plugin) && typeof plugin.id === 'string') pluginIds.add(plugin.id)
  }
  const documentEntities = new Map<string, { outputName: string; entity: AdapterEntity }>()
  if (Object.keys(raw.adapter_documents).length !== Object.keys(raw.adapters).length) {
    throw new Error('Adapter document outputs do not match configured adapters.')
  }
  for (const [outputName, rawDocument] of Object.entries(raw.adapter_documents)) {
    const adapter = raw.adapters[outputName]
    if (!isObject(adapter) || typeof adapter.adapter_name !== 'string') {
      throw new Error(`Adapter document has no configured owner: ${outputName}`)
    }
    assertAdapterDocument(
      rawDocument,
      outputName,
      adapter.adapter_name,
      raw.route_endpoint_ids as Record<string, string>,
      pluginIds,
    )
    for (const entity of (rawDocument).entities) {
      if (documentEntities.has(entity.id)) throw new Error(`Duplicate adapter entity identity: ${entity.id}`)
      documentEntities.set(entity.id, { outputName, entity })
    }
  }
  if (!Object.prototype.hasOwnProperty.call(raw.adapters, raw.primary_adapter_output)) {
    throw new Error('Primary adapter output has no configured adapter.')
  }

  for (const [index, state] of raw.plugin_states.entries()) {
    if (!isObject(state)) throw new Error(`Plugin state invalid: ${index}`)
    if (typeof state.identity !== 'string' || !state.identity) {
      throw new Error(`Plugin state identity invalid: ${index}`)
    }
    if (!isObject(state.scope)) throw new Error(`Plugin state scope invalid: ${index}`)
    if (state.scope.kind !== 'app' && state.scope.kind !== 'stack') {
      throw new Error(`Plugin state scope.kind invalid: ${index}`)
    }
    if (typeof state.scope.id !== 'string' || !state.scope.id) {
      throw new Error(`Plugin state scope.id invalid: ${index}`)
    }
    if (typeof state.scope.name !== 'string' || !state.scope.name) {
      throw new Error(`Plugin state scope.name invalid: ${index}`)
    }
    if (!(state.scope.stack_name === null || typeof state.scope.stack_name === 'string')) {
      throw new Error(`Plugin state scope.stack_name invalid: ${index}`)
    }
    if (!['installed', 'selected', 'disabled', 'configuration-required', 'ready', 'failed'].includes(state.status as string)) {
      throw new Error(`Plugin state status invalid: ${index}`)
    }
    if (!['installed', 'explicit', 'disabled'].includes(state.source as string)) {
      throw new Error(`Plugin state source invalid: ${index}`)
    }
    if (!(state.distribution === null || typeof state.distribution === 'string')) {
      throw new Error(`Plugin state distribution invalid: ${index}`)
    }
    if (!(state.entry_point === null || typeof state.entry_point === 'string')) {
      throw new Error(`Plugin state entry_point invalid: ${index}`)
    }
    if (typeof state.reason !== 'string') throw new Error(`Plugin state reason invalid: ${index}`)
    if (!(state.plugin === null || typeof state.plugin === 'string')) {
      throw new Error(`Plugin state plugin invalid: ${index}`)
    }
  }

  for (const [index, diagnostic] of raw.plugin_diagnostics.entries()) {
    if (!isObject(diagnostic)) throw new Error(`Plugin diagnostic invalid: ${index}`)
    for (const field of ['code', 'plugin', 'scope', 'status', 'reason', 'behavior', 'remedy']) {
      if (typeof diagnostic[field] !== 'string' || !diagnostic[field]) {
        throw new Error(`Plugin diagnostic ${field} invalid: ${index}`)
      }
    }
    assertStringArray(diagnostic.locations, `Plugin diagnostic locations invalid: ${index}`)
  }

  for (const [applicationName, application] of Object.entries(raw.applications || {})) {
    if (!isObject(application)) throw new Error(`Application payload invalid: ${applicationName}`)
    if (application.name !== applicationName) throw new Error(`Application name mismatch: ${applicationName}`)
    if (application.mode !== 'merge' && application.mode !== 'preserve') {
      throw new Error(`Application mode invalid: ${applicationName}`)
    }
    if (application.mount_path !== null && typeof application.mount_path !== 'string') {
      throw new Error(`Application mount_path invalid: ${applicationName}`)
    }
    if (typeof application.project_key !== 'string' || !application.project_key) {
      throw new Error(`Application project_key invalid: ${applicationName}`)
    }
    if (typeof application.runtime_status !== 'string' || !application.runtime_status) {
      throw new Error(`Application runtime_status invalid: ${applicationName}`)
    }
  }

  for (const [id, endpoint] of Object.entries(raw.endpoints)) {
    if (!isObject(endpoint)) throw new Error(`Invalid endpoint payload: ${id}`)
    if (typeof endpoint.id !== 'string' || !endpoint.id) throw new Error(`Endpoint missing id: ${id}`)
    if (endpoint.id !== id) throw new Error(`Endpoint ID does not match index: ${id}`)
    if (typeof endpoint.method !== 'string' || !endpoint.method) throw new Error(`Endpoint missing method: ${id}`)
    if (typeof endpoint.path !== 'string' || !endpoint.path) throw new Error(`Endpoint missing path: ${id}`)
    if (!(endpoint.summary === null || typeof endpoint.summary === 'string')) throw new Error(`Endpoint missing summary: ${id}`)
    if (!(endpoint.description === null || typeof endpoint.description === 'string')) {
      throw new Error(`Endpoint missing description: ${id}`)
    }
    if (!Array.isArray(endpoint.tags)) throw new Error(`Endpoint missing tags: ${id}`)
    if (!('request_schema_resolved' in endpoint)) throw new Error(`Endpoint missing request_schema_resolved: ${id}`)
    if (!('response_schema_resolved' in endpoint)) throw new Error(`Endpoint missing response_schema_resolved: ${id}`)
    if (typeof endpoint.stack_id !== 'string' || !endpoint.stack_id) throw new Error(`Endpoint missing stack_id: ${id}`)
    if (typeof endpoint.method_name !== 'string' || !endpoint.method_name) throw new Error(`Endpoint missing method_name: ${id}`)
    if (!(endpoint.model_id === null || typeof endpoint.model_id === 'string')) {
      throw new Error(`Endpoint missing model_id: ${id}`)
    }
    if (typeof endpoint.model_id === 'string' && !endpoint.model_id.trim()) {
      throw new Error(`Endpoint missing model_id: ${id}`)
    }
    if (Object.prototype.hasOwnProperty.call(endpoint, 'source_model_id')) {
      if (!(endpoint.source_model_id === null || typeof endpoint.source_model_id === 'string')) {
        throw new Error(`Endpoint source_model_id invalid: ${id}`)
      }
      if (typeof endpoint.source_model_id === 'string' && !endpoint.source_model_id.trim()) {
        throw new Error(`Endpoint source_model_id invalid: ${id}`)
      }
    }
    if (!isObject(endpoint.adapter_exposure)) throw new Error(`Endpoint missing adapter_exposure: ${id}`)
    assertExposureGroupsMatch(id, endpoint.adapter_exposure, raw.endpoint_exposure[id])
    if (!isObject(endpoint.adapter_entity_ids)) throw new Error(`Endpoint missing adapter_entity_ids: ${id}`)
    const endpointEntityIds: Record<string, string[]> = {}
    for (const [outputName, ids] of Object.entries(endpoint.adapter_entity_ids)) {
      assertStringArray(ids, `Endpoint adapter_entity_ids invalid: ${id}.${outputName}`)
      endpointEntityIds[outputName] = ids
      if (new Set(ids).size !== ids.length) throw new Error(`Endpoint adapter_entity_ids has duplicates: ${id}.${outputName}`)
      for (const entityId of ids) {
        if (documentEntities.get(entityId)?.outputName !== outputName) {
          throw new Error(`Endpoint adapter_entity_ids has an unknown entity: ${id}.${outputName}`)
        }
      }
      const expected = [...documentEntities.values()]
        .filter(({ outputName: owner, entity }) => owner === outputName && entity.origin === 'endpoint'
          && typeof entity.route_id === 'string' && routeEndpointIds[entity.route_id] === id)
        .map(({ entity }) => entity.id)
        .sort()
      if (JSON.stringify([...ids].sort()) !== JSON.stringify(expected)) {
        throw new Error(`Endpoint adapter_entity_ids references do not match documentation: ${id}.${outputName}`)
      }
    }
    for (const { outputName: owner, entity } of documentEntities.values()) {
      if (entity.origin === 'endpoint' && typeof entity.route_id === 'string'
        && raw.route_endpoint_ids[entity.route_id] === id && !Object.prototype.hasOwnProperty.call(endpoint.adapter_entity_ids, owner)) {
        throw new Error(`Endpoint missing adapter_entity_ids: ${id}.${owner}`)
      }
    }
    for (const [outputName, exposures] of Object.entries(endpoint.adapter_exposure)) {
      if (!Array.isArray(exposures)) throw new Error(`Endpoint adapter_exposure list invalid: ${id}.${outputName}`)
      assertUniqueExposures(exposures as DevtoolsAdapterExposure[], `${id}.${outputName}`)
      for (const [index, exposure] of exposures.entries()) {
        const owner = `${id}.${outputName}.${index}`
        assertExposure(exposure, owner, raw.route_endpoint_ids as Record<string, string>)
        if (exposure.output_name !== outputName || raw.route_endpoint_ids[exposure.route_id] !== id) {
          throw new Error(`Endpoint exposure ownership invalid: ${owner}`)
        }
        const entityId = exposure.metadata.documentation_entity_id
        if (entityId === undefined || entityId === null) continue
        const referenced = documentEntities.get(entityId)
        const contract = expectedEntityContract(exposure)
        if (!referenced || !contract || referenced.outputName !== outputName
          || referenced.entity.route_id !== exposure.route_id
          || referenced.entity.surface_id !== adapterDocumentationId(outputName, exposure.surface_name)
          || referenced.entity.kind !== contract.kind || exposure.transport !== contract.transport
          || !endpointEntityIds[outputName]?.includes(referenced.entity.id)) {
          throw new Error(`Endpoint exposure documentation reference invalid: ${owner}`)
        }
        assertNativeExposureIdentity(exposure, referenced.entity, owner)
      }
    }
    if (!isObject(endpoint.snippets)) throw new Error(`Endpoint missing snippets: ${id}`)
    if (typeof endpoint.snippets.javascript !== 'string' || typeof endpoint.snippets.python !== 'string') {
      throw new Error(`Endpoint snippets invalid: ${id}`)
    }
  }

  for (const endpointId of Object.keys(raw.endpoint_exposure)) {
    if (!Object.prototype.hasOwnProperty.call(raw.endpoints, endpointId)) {
      throw new Error(`Endpoint exposure has unknown endpoint: ${endpointId}`)
    }
  }
  for (const [routeId, endpointId] of Object.entries(routeEndpointIds)) {
    const endpoint = raw.endpoints[endpointId]
    if (!isObject(endpoint) || endpoint.id !== endpointId) throw new Error(`Route endpoint reference is unknown: ${routeId}`)
  }

  for (const [id, model] of Object.entries(raw.models)) {
    if (!isObject(model)) throw new Error(`Model payload invalid: ${id}`)
    if (Object.prototype.hasOwnProperty.call(model, 'kind') && !(model.kind === null || typeof model.kind === 'string')) {
      throw new Error(`Model kind invalid: ${id}`)
    }
    if (Object.prototype.hasOwnProperty.call(model, 'plugin_name') && !(model.plugin_name === null || typeof model.plugin_name === 'string')) {
      throw new Error(`Model plugin_name invalid: ${id}`)
    }
    if (!Array.isArray(model.fields)) throw new Error(`Model missing fields: ${id}`)
    if (!Array.isArray(model.indexes)) throw new Error(`Model missing indexes: ${id}`)
    if (!isObject(model.enums)) throw new Error(`Model missing enums: ${id}`)
    if (!isObject(model.namespaces)) throw new Error(`Model missing namespaces: ${id}`)
    if (!isObject(model.routes)) {
      throw new Error(`Model routes invalid: ${id}`)
    }
    if (!isObject(model.schemas)) throw new Error(`Model schemas invalid: ${id}`)
    if (Object.prototype.hasOwnProperty.call(model.schemas, 'input') && !isObject(model.schemas.input)) {
      throw new Error(`Model schemas.input invalid: ${id}`)
    }
    if (Object.prototype.hasOwnProperty.call(model.schemas, 'output') && !isObject(model.schemas.output)) {
      throw new Error(`Model schemas.output invalid: ${id}`)
    }
    if (!Array.isArray(model.stack_ids)) throw new Error(`Model missing stack_ids: ${id}`)
    if (!Array.isArray(model.endpoint_ids)) throw new Error(`Model missing endpoint_ids: ${id}`)
  }

  for (const [id, stack] of Object.entries(raw.stacks)) {
    if (!isObject(stack)) throw new Error(`Stack payload invalid: ${id}`)
    if (Object.prototype.hasOwnProperty.call(stack, 'kind') && typeof stack.kind !== 'string') {
      throw new Error(`Stack kind invalid: ${id}`)
    }
    if (typeof stack.primary_model_id !== 'string' || !stack.primary_model_id) {
      throw new Error(`Stack missing primary_model_id: ${id}`)
    }
    if (!Array.isArray(stack.model_ids)) throw new Error(`Stack missing model_ids: ${id}`)
    if (!Array.isArray(stack.plugin_application_ids)) {
      throw new Error(`Stack missing plugin_application_ids: ${id}`)
    }
    if (Object.prototype.hasOwnProperty.call(stack, 'surface_ids') && !Array.isArray(stack.surface_ids)) {
      throw new Error(`Stack surface_ids invalid: ${id}`)
    }
    if (!Array.isArray(stack.endpoint_ids)) throw new Error(`Stack missing endpoint_ids: ${id}`)
  }
}

export const validateDevtoolsView = (payload: unknown): payload is DevtoolsViewV5 => {
  try {
    assertDevtoolsViewV5(payload)
    return true
  } catch {
    return false
  }
}
