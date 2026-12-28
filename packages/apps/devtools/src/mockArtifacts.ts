import type { AdapterDocument, AdapterEntity, AdapterSurface } from './adapterDocumentation'
import { adapterDocumentationId } from './adapterDocumentation'
import type { DevtoolsAdapterExposure, DevtoolsEndpoint, DevtoolsViewV5 } from './devtoolsView'

export type DemoArtifactId = 'exhaustive'

type DemoArtifactDefinition = {
  label: string
  description: string
  artifacts: DevtoolsViewV5
}

type MockEndpointInput = Omit<DevtoolsEndpoint, 'adapter_exposure' | 'adapter_entity_ids'> &
  Partial<Pick<DevtoolsEndpoint, 'adapter_exposure' | 'adapter_entity_ids'>>

const withEndpointDefaults = (endpoint: MockEndpointInput): DevtoolsEndpoint => ({
  ...endpoint,
  adapter_exposure: endpoint.adapter_exposure ?? {},
  adapter_entity_ids: endpoint.adapter_entity_ids ?? {},
})

function requirement(id: string, status: AdapterDocument['requirements'][number]['status'], required = true) {
  return { id, kind: 'capability' as const, title: id, description: `Current status: ${status}.`, required, status, evidence: null, remediation: null, plugin_ids: [] }
}

function makeEntity(
  outputName: string,
  surfaceName: string,
  kind: AdapterEntity['kind'],
  identity: string,
  routeId: string | null,
  origin: AdapterEntity['origin'],
  nativeContract: AdapterEntity['native_contract'],
  name: string,
  inputSchema: AdapterEntity['input_schema'] = null,
): AdapterEntity {
  return {
    id: adapterDocumentationId(outputName, surfaceName, kind, identity),
    surface_id: adapterDocumentationId(outputName, surfaceName),
    route_id: routeId,
    kind,
    origin,
    name,
    title: null,
    description: `${name} native contract.`,
    enabled: true,
    requirements: [],
    input_schema: inputSchema,
    output_schema: null,
    schema_source: inputSchema === null ? 'none' : 'native',
    native_contract: nativeContract,
    examples: [],
  }
}

function makeDocument(outputName: string, adapterName: string, surfaceRows: Array<{
  name: string
  interface: string
  description: string
  transports: AdapterSurface['transports']
  requirements?: AdapterSurface['requirements']
  entities: AdapterEntity[]
}>): AdapterDocument {
  const surfaces: AdapterSurface[] = surfaceRows.map<AdapterSurface>((row) => ({
    id: adapterDocumentationId(outputName, row.name),
    name: row.name,
    interface: row.interface,
    description: row.description,
    status: 'configured',
    transports: row.transports,
    requirements: row.requirements || [],
    entity_ids: row.entities.map((entity) => entity.id).sort(),
  })).sort((left, right) => left.id.localeCompare(right.id))
  const entities = surfaceRows.flatMap((row) => row.entities).sort((left, right) => left.id.localeCompare(right.id))
  return {
    version: 1,
    output_name: outputName,
    adapter_name: adapterName,
    title: adapterName,
    description: `${adapterName} managed adapter documentation.`,
    status: 'configured',
    catalog_scope: 'managed',
    packages: [],
    requirements: [requirement(`${outputName}:configured`, 'satisfied', false), requirement(`${outputName}:optional-capability`, 'unknown', false)],
    surfaces,
    entities,
  }
}

function makeExposure(
  routeId: string,
  outputName: string,
  adapterName: string,
  surfaceName: string,
  transport: DevtoolsAdapterExposure['transport'],
  kind: string,
  name: string,
  entityId: string,
  tags: string[],
): DevtoolsAdapterExposure {
  return {
    route_id: routeId,
    output_name: outputName,
    adapter_name: adapterName,
    surface_name: surfaceName,
    transport,
    visible: true,
    kind,
    name,
    tags,
    description: `${name} exposure.`,
    metadata: { documentation_entity_id: entityId },
  }
}

function populateExhaustiveTopology(artifacts: DevtoolsViewV5): void {
  artifacts.version = 5
  artifacts.primary_adapter_output = 'starlette'
  artifacts.route_endpoint_ids = Object.fromEntries(Object.keys(artifacts.endpoints).map((id) => [id, id]))
  const routeIds = Object.keys(artifacts.endpoints)
  const starletteEntities = routeIds.map((routeId) => {
    const endpoint = artifacts.endpoints[routeId]
    const method = String(endpoint.method).toUpperCase()
    const identity = `${method} ${endpoint.path}`
    return makeEntity('starlette', 'default', 'http.operation', identity, routeId, 'endpoint', {
      method, path: endpoint.path, operation: { operationId: endpoint.method_name }, components: {},
    }, endpoint.method_name, endpoint.request_schema_resolved === null ? null : endpoint.request_schema_resolved as AdapterEntity['input_schema'])
  })
  const starlette = makeDocument('starlette', 'starlette', [{
    name: 'default', interface: 'http', description: 'Primary HTTP application.',
    transports: [{ kind: 'http', path: '/', url_template: '{base_url}/', command_template: null }], entities: starletteEntities,
  }])

  const mcpRoute = artifacts.endpoints['Billing.create_invoice'] ? 'Billing.create_invoice' : routeIds[0]
  const toolSchema = { type: 'object', properties: { amount: { type: 'number' } }, required: ['amount'], additionalProperties: false }
  const mcpInput = { $ref: '#/$defs/InvoiceInput', $defs: { InvoiceInput: toolSchema } }
  const mcpTool = makeEntity('fastmcp', 'billing', 'mcp.tool', 'create_invoice', mcpRoute, 'endpoint', {
    name: 'create_invoice', inputSchema: mcpInput, outputSchema: { type: 'object' },
    description: 'Create invoice.', annotations: { readOnlyHint: false },
  }, 'create_invoice', mcpInput)
  const mcpPrompt = makeEntity('fastmcp', 'billing', 'mcp.prompt', 'create_invoice', mcpRoute, 'endpoint', {
    name: 'create_invoice', arguments: [{ name: 'amount', required: true, description: 'Invoice amount.' }],
  }, 'create_invoice', toolSchema)
  const mcpResource = makeEntity('fastmcp', 'operations', 'mcp.resource', 'stackemic://billing/invoices', mcpRoute, 'endpoint', {
    name: 'invoice_resource', uri: 'stackemic://billing/invoices', mimeType: 'application/json',
  }, 'invoice_resource')
  const fastmcp = makeDocument('fastmcp', 'fastmcp', [
    { name: 'billing', interface: 'mcp', description: 'Billing server with tool and prompt roles.', transports: [{ kind: 'streamable-http', path: null, url_template: '{base_url}/mcp/billing', command_template: null }], entities: [mcpTool, mcpPrompt] },
    { name: 'operations', interface: 'mcp', description: 'Operations server.', transports: [{ kind: 'stdio', path: null, url_template: null, command_template: 'stackemic mcp serve --server operations' }], requirements: [requirement('operations:launcher', 'unknown')], entities: [mcpResource] },
  ])
  const cliEntity = makeEntity('cli', 'operator', 'cli.command', adapterDocumentationId('admin', 'rebuild'), null, 'native-local', {
    path: ['admin', 'rebuild'], help: 'Rebuild local artifacts.', parameters: [], output_format: 'json',
  }, 'admin rebuild')
  const cli = makeDocument('cli', 'cli', [{ name: 'operator', interface: 'cli', description: 'Operator command tree.', transports: [{ kind: 'cli', path: null, url_template: null, command_template: 'stackemic admin rebuild' }], entities: [cliEntity] }])
  const swaggerEntity = makeEntity('swagger', 'openapi', 'openapi.document', '/openapi.json', null, 'infrastructure', {
    document_path: '/openapi.json', dashboard_path: '/docs', title: 'Demo API', target_base_url: null,
  }, 'OpenAPI document')
  const swagger = makeDocument('swagger', 'swagger', [{ name: 'openapi', interface: 'openapi', description: 'Published API documentation.', transports: [{ kind: 'http', path: '/openapi.json', url_template: '{base_url}/openapi.json', command_template: null }], entities: [swaggerEntity] }])

  artifacts.adapter_documents = { starlette, fastmcp, cli, swagger }
  artifacts.plugins = {
    'app:app:fastmcp:default': {
      id: 'app:app:fastmcp:default', name: 'fastmcp:default', class_name: 'FastMCPPlugin',
      module: 'stackemic.adapters.fastmcp.plugins.plugin', source: 'explicit',
      scope: { kind: 'app', id: 'app', name: 'app', stack_name: null },
      contribution_kinds: ['adapter_extensions'], options: { server: 'default', auth: 'inherit' },
      requirements: [{ kind: 'adapter', name: 'fastmcp', required: true, reason: 'FastMCPPlugin requires FastMCPAdapter.' }],
      adapter_extensions: { fastmcp: [{ include: ['demo_exhaustive:Billing.*'], exclude: [], namespace: 'billing', default_resource_gets: true, default_mutation_tools: true, stack_scope_id: null }] },
    },
    'stack:demo_exhaustive:Billing:fastmcp:default': {
      id: 'stack:demo_exhaustive:Billing:fastmcp:default', name: 'fastmcp:default', class_name: 'FastMCPPlugin',
      module: 'stackemic.adapters.fastmcp.plugins.plugin', source: 'explicit',
      scope: { kind: 'stack', id: 'demo_exhaustive:Billing', name: 'Billing', stack_name: 'Billing' },
      contribution_kinds: ['adapter_extensions'], options: { server: 'default', auth: 'inherit', namespace: 'billing' },
      requirements: [{ kind: 'adapter', name: 'fastmcp', required: true, reason: 'FastMCPPlugin requires FastMCPAdapter.' }],
      adapter_extensions: { fastmcp: [{ include: ['demo_exhaustive:Billing.*'], exclude: ['demo_exhaustive:Billing.bulk_create_invoice'], namespace: 'billing', default_resource_gets: true, default_mutation_tools: false, stack_scope_id: 'demo_exhaustive:Billing' }] },
    },
  }
  artifacts.endpoint_exposure = {}
  for (const [routeId, endpoint] of Object.entries(artifacts.endpoints)) {
    endpoint.adapter_exposure = {}
    endpoint.adapter_entity_ids = {}
    artifacts.endpoint_exposure[routeId] = {}
  }
  for (const [document, entity] of [
    ...starlette.entities.map((entity) => [starlette, entity] as const),
    ...fastmcp.entities.map((entity) => [fastmcp, entity] as const),
  ]) {
    if (entity.origin !== 'endpoint' || !entity.route_id) continue
    const endpoint = artifacts.endpoints[entity.route_id]
    const surface = document.surfaces.find((item) => item.id === entity.surface_id)!
    const outputName = document.output_name
    const summaryKind = entity.kind === 'http.operation' ? 'route'
      : entity.kind === 'mcp.tool' ? 'tool' : entity.kind === 'mcp.prompt' ? 'prompt'
        : entity.kind === 'mcp.resource' ? 'resource' : entity.kind === 'mcp.resource-template' ? 'resource_template' : entity.kind
    const transport = entity.kind === 'http.operation' ? 'http' : 'mcp'
    const exposure = makeExposure(entity.route_id, outputName, document.adapter_name, surface.name, transport, summaryKind, entity.name, entity.id, endpoint.tags)
    endpoint.adapter_exposure[outputName] ||= []
    endpoint.adapter_exposure[outputName].push(exposure)
    endpoint.adapter_entity_ids[outputName] ||= []
    endpoint.adapter_entity_ids[outputName].push(entity.id)
    artifacts.endpoint_exposure[entity.route_id][outputName] ||= []
    artifacts.endpoint_exposure[entity.route_id][outputName].push(exposure)
  }
  for (const endpoint of Object.values(artifacts.endpoints)) {
    for (const exposures of Object.values(endpoint.adapter_exposure)) {
      exposures.sort((left, right) => left.surface_name.localeCompare(right.surface_name) || String(left.kind).localeCompare(String(right.kind)))
    }
    for (const ids of Object.values(endpoint.adapter_entity_ids)) ids.sort()
  }
  const adapterNames = ['starlette', 'fastmcp', 'cli', 'swagger']
  const allExposures = Object.values(artifacts.endpoint_exposure)
    .flatMap((byOutput) => Object.values(byOutput).flat())
  artifacts.adapters = Object.fromEntries(adapterNames.map((name) => {
    const exposures = allExposures.filter((exposure) => exposure.output_name === name)
    const document = artifacts.adapter_documents[name]
    const visibleEntityIds = new Set(exposures
      .filter((exposure) => exposure.visible)
      .map((exposure) => exposure.metadata.documentation_entity_id))
    return [name, {
      output_name: name,
      adapter_name: name,
      kind: name === 'starlette' ? 'asgi' : name === 'fastmcp' ? 'server' : name,
      is_primary: name === 'starlette',
      route_count: new Set(exposures.map((exposure) => exposure.route_id)).size,
      visible_route_count: new Set(exposures.filter((exposure) => exposure.visible).map((exposure) => exposure.route_id)).size,
      exposure_count: exposures.length,
      entity_count: document.entities.length,
      visible_entity_count: visibleEntityIds.size,
      transports: [...new Set(exposures.map((exposure) => exposure.transport))].sort(),
      metadata: {},
    }]
  }))
  artifacts.stacks['demo_exhaustive:User'].plugin_application_ids = []
  artifacts.stacks['demo_exhaustive:Workspace'].plugin_application_ids = []
  artifacts.stacks['demo_exhaustive:Billing'].plugin_application_ids = ['stack:demo_exhaustive:Billing:fastmcp:default']
  artifacts.stacks['demo_exhaustive:Diagnostics'].plugin_application_ids = []
}

const EXHAUSTIVE_ARTIFACT: DevtoolsViewV5 = {
  version: 5,
  app_graph: {
    config_version: 2,
    generated_at: '2026-10-01T12:00:00Z',
    hash: 'full-config',
    models: {},
    routes: [{ id: 'route-1', metadata: { exact: '<script>never execute</script>' } }],
    stacks: {},
    interfaces: [{ name: 'custom-interface' }],
  },
  generated_at: new Date().toISOString(),
  source_artifacts_version: 3,
  primary_adapter_output: 'starlette',
  adapters: {},
  adapter_documents: {},
  plugins: {},
  plugin_states: [],
  plugin_diagnostics: [],
  applications: {},
  endpoint_exposure: {},
  route_endpoint_ids: {},
  endpoints: {
    'User.list_users': withEndpointDefaults({
      id: 'User.list_users',
      method: 'GET',
      path: '/api/users',
      summary: 'List users',
      description: 'Returns users with optional search and limit.',
      tags: ['users'],
      request_schema_resolved: null,
      response_schema_resolved: {
        type: 'array',
        items: {
          type: 'object',
          properties: { id: { type: 'string' }, email: { type: 'string' }, status: { type: 'string' } },
          required: ['id', 'email'],
        },
      },
      stack_id: 'demo_exhaustive:User',
      method_name: 'list',
      model_id: 'demo_exhaustive:User',
      snippets: {
        javascript: "import { User } from 'stackemic'\n\nawait User.list({ search: string, limit: string });",
        python: 'from demo_exhaustive import User\n\nUser.list(search=str, limit=str)',
      },
    }),
    'User.get_user': withEndpointDefaults({
      id: 'User.get_user',
      method: 'GET',
      path: '/api/users/{user_id}',
      summary: 'Get user',
      description: null,
      tags: ['users'],
      request_schema_resolved: null,
      response_schema_resolved: {
        type: 'object',
        properties: { id: { type: 'string' }, email: { type: 'string' }, status: { type: 'string' } },
        required: ['id', 'email'],
      },
      stack_id: 'demo_exhaustive:User',
      method_name: 'get',
      model_id: 'demo_exhaustive:User',
      snippets: {
        javascript: "import { User } from 'stackemic'\n\nawait User.get({ user_id: string });",
        python: 'from demo_exhaustive import User\n\nUser.get(user_id=str)',
      },
    }),
    'Workspace.get_workspace': withEndpointDefaults({
      id: 'Workspace.get_workspace',
      method: 'GET',
      path: '/api/workspaces/{workspace_id}',
      summary: 'Get workspace',
      description: 'Composite model namespace from related metadata.',
      tags: ['workspace'],
      request_schema_resolved: null,
      response_schema_resolved: {
        type: 'object',
        properties: { id: { type: 'string' }, name: { type: 'string' } },
        required: ['id', 'name'],
      },
      stack_id: 'demo_exhaustive:Workspace',
      method_name: 'get',
      model_id: 'demo_exhaustive:Workspace',
      snippets: {
        javascript: "import { Workspace } from 'stackemic'\n\nawait Workspace.get({ workspace_id: string });",
        python: 'from demo_exhaustive import Workspace\n\nWorkspace.get(workspace_id=str)',
      },
    }),
    'Billing.get_invoice': withEndpointDefaults({
      id: 'Billing.get_invoice',
      method: 'GET',
      path: '/api/invoices/{invoice_id}',
      summary: 'Get invoice',
      description: null,
      tags: ['billing'],
      request_schema_resolved: null,
      response_schema_resolved: {
        type: 'object',
        properties: { id: { type: 'integer' }, total: { type: 'number' } },
        required: ['id'],
      },
      stack_id: 'demo_exhaustive:Billing',
      method_name: 'get',
      model_id: 'demo_exhaustive:Billing',
      snippets: {
        javascript: "import { Billing } from 'stackemic'\n\nawait Billing.get({ invoice_id: string });",
        python: 'from demo_exhaustive import Billing\n\nBilling.get(invoice_id=str)',
      },
    }),
    'Billing.create_invoice': withEndpointDefaults({
      id: 'Billing.create_invoice',
      method: 'POST',
      path: '/api/invoices/create',
      summary: 'Create invoice',
      description: null,
      tags: ['billing'],
      request_schema_resolved: { type: 'object', properties: { total: { type: 'number' } }, required: ['total'] },
      response_schema_resolved: {
        type: 'object',
        properties: { id: { type: 'integer' }, total: { type: 'number' } },
        required: ['id', 'total'],
      },
      stack_id: 'demo_exhaustive:Billing',
      method_name: 'create',
      model_id: 'demo_exhaustive:Billing',
      snippets: {
        javascript: "import { Billing } from 'stackemic'\n\nawait Billing.create({ total: number });",
        python: 'from demo_exhaustive import Billing\n\nBilling.create(total=float)',
      },
    }),
    'Billing.bulk_create_invoice': withEndpointDefaults({
      id: 'Billing.bulk_create_invoice',
      method: 'POST',
      path: '/api/invoices/bulk_create',
      summary: 'Bulk create invoices',
      description: 'Explicit authored collection endpoint.',
      tags: ['billing'],
      request_schema_resolved: {
        type: 'object',
        properties: {
          items: {
            type: 'array',
            items: { type: 'object', properties: { total: { type: 'number' } }, required: ['total'] },
          },
        },
        required: ['items'],
      },
      response_schema_resolved: { type: 'object', properties: { ok: { type: 'boolean' } } },
      stack_id: 'demo_exhaustive:Billing',
      method_name: 'bulk_create',
      model_id: 'demo_exhaustive:Billing',
      snippets: {
        javascript: "import { Billing } from 'stackemic'\n\nawait Billing.bulk_create({ items: [{ total: number }] });",
        python: "from demo_exhaustive import Billing\n\nBilling.bulk_create(items=[{'total': float}])",
      },
    }),
    'Billing.stream_invoices': withEndpointDefaults({
      id: 'Billing.stream_invoices',
      method: 'GET',
      path: '/api/invoices/stream',
      summary: 'Stream invoices',
      description: null,
      tags: ['billing'],
      request_schema_resolved: { type: 'object', properties: { cursor: { type: 'string' } } },
      response_schema_resolved: { type: 'object', properties: { data: { type: 'array', items: { type: 'object' } } } },
      stack_id: 'demo_exhaustive:Billing',
      method_name: 'stream_list',
      model_id: 'demo_exhaustive:Billing',
      snippets: {
        javascript: "import { Billing } from 'stackemic'\n\nawait Billing.stream_list({ cursor: string });",
        python: 'from demo_exhaustive import Billing\n\nBilling.stream_list(cursor=str)',
      },
    }),
    'Diagnostics.ping': withEndpointDefaults({
      id: 'Diagnostics.ping',
      method: 'GET',
      path: '/api/diagnostics/ping',
      summary: 'Ping',
      description: 'Transport-only diagnostics endpoint.',
      tags: ['diagnostics'],
      request_schema_resolved: null,
      response_schema_resolved: { type: 'string' },
      stack_id: 'demo_exhaustive:Diagnostics',
      method_name: 'ping',
      model_id: 'demo_exhaustive:Diagnostics',
      snippets: {
        javascript:
          "import { stackemic } from 'stackemic'\n\nawait stackemic.client.request('Diagnostics.ping', { pathParams: {}, query: { verbose: \"\" }, body: {} });",
        python: "import requests\n\nrequests.request('GET', '/api/diagnostics/ping', params={'verbose': ''}, data={})",
      },
    }),
    'Diagnostics.lookup': withEndpointDefaults({
      id: 'Diagnostics.lookup',
      method: 'GET',
      path: '/api/diagnostics/lookup/{id}',
      summary: 'Lookup',
      description: null,
      tags: ['diagnostics'],
      request_schema_resolved: null,
      response_schema_resolved: { type: 'string' },
      stack_id: 'demo_exhaustive:Diagnostics',
      method_name: 'lookup',
      model_id: 'demo_exhaustive:Diagnostics',
      snippets: {
        javascript:
          "import { stackemic } from 'stackemic'\n\nawait stackemic.client.request('Diagnostics.lookup', { pathParams: { id: \"\" }, query: {}, body: {} });",
        python: "import requests\n\nrequests.request('GET', '/api/diagnostics/lookup/{id}', params={}, data={})",
      },
    }),
  },
  models: {
    'demo_exhaustive:User': {
      id: 'demo_exhaustive:User',
      name: 'User',
      summary: 'User profile and account model.',
      description: 'Expose account reads and writes for user management.',
      module: 'demo_exhaustive',
      table_name: 'users',
      kind: 'model',
      plugin_name: null,
      fields: [
        { name: 'id', type: 'string', required: true, default: null, constraints: {} },
        { name: 'email', type: 'string', required: true, default: null, constraints: {} },
        { name: 'status', type: 'string', required: true, default: 'draft', constraints: {} },
      ],
      indexes: [{ name: 'uq_users_email', fields: ['email'], unique: true }],
      enums: { status: ['draft', 'published'] },
      namespaces: { account: 'demo_exhaustive:User' },
      routes: {},
      schemas: { input: {}, output: {} },
      stack_ids: ['demo_exhaustive:User'],
      endpoint_ids: ['User.list_users', 'User.get_user'],
    },
    'demo_exhaustive:Workspace': {
      id: 'demo_exhaustive:Workspace',
      name: 'Workspace',
      summary: 'Workspace model.',
      description: 'Manage workspace lifecycle and metadata.',
      module: 'demo_exhaustive',
      table_name: 'workspaces',
      kind: 'model',
      plugin_name: null,
      fields: [
        { name: 'id', type: 'string', required: true, default: null, constraints: {} },
        { name: 'name', type: 'string', required: true, default: null, constraints: {} },
      ],
      indexes: [{ name: 'ix_workspaces_name', fields: ['name'], unique: false }],
      enums: {},
      namespaces: { owner: 'demo_exhaustive:User' },
      routes: {},
      schemas: { input: {}, output: {} },
      stack_ids: ['demo_exhaustive:Workspace'],
      endpoint_ids: ['Workspace.get_workspace'],
    },
    'demo_exhaustive:Billing': {
      id: 'demo_exhaustive:Billing',
      name: 'Billing',
      summary: 'Billing model.',
      description: 'Create and track invoices from users and workspaces.',
      module: 'demo_exhaustive',
      table_name: 'billings',
      kind: 'model',
      plugin_name: null,
      fields: [
        { name: 'id', type: 'integer', required: true, default: null, constraints: {} },
        { name: 'total', type: 'number', required: true, default: null, constraints: {} },
      ],
      indexes: [{ name: 'ix_billing_total', fields: ['total'], unique: false }],
      enums: {},
      namespaces: { workspace: 'demo_exhaustive:Workspace' },
      routes: {
        get: {
          http_method: 'GET',
          route: '{invoice_id}',
          path: '/api/invoices/{invoice_id}',
          openapi_path: '/api/invoices/{invoice_id}',
          doc: { summary: 'Get invoice', description: '' },
          summary: 'Get invoice',
          is_async: false,
          stream: false,
          permissions: [],
          rate_limit: null,
          operation_id: 'Billing.get_invoice',
          path_params: ['invoice_id'],
          query_params: [],
          has_body: false,
          request_required: false,
          success_status: '200',
        },
        create: {
          http_method: 'POST',
          route: 'create',
          path: '/api/invoices/create',
          openapi_path: '/api/invoices/create',
          doc: { summary: 'Create invoice', description: '' },
          summary: 'Create invoice',
          is_async: false,
          stream: false,
          permissions: [],
          rate_limit: null,
          operation_id: 'Billing.create_invoice',
          path_params: [],
          query_params: [],
          has_body: true,
          request_required: true,
          success_status: '200',
        },
        bulk_create: {
          http_method: 'POST',
          route: 'bulk_create',
          path: '/api/invoices/bulk_create',
          openapi_path: '/api/invoices/bulk_create',
          doc: { summary: 'Bulk create invoices', description: '' },
          summary: 'Bulk create invoices',
          is_async: false,
          stream: false,
          permissions: [],
          rate_limit: null,
          operation_id: 'Billing.bulk_create_invoice',
          path_params: [],
          query_params: [],
          has_body: true,
          request_required: true,
          success_status: '200',
        },
        stream_list: {
          http_method: 'GET',
          route: 'stream',
          path: '/api/invoices/stream',
          openapi_path: '/api/invoices/stream',
          doc: { summary: 'Stream invoices', description: '' },
          summary: 'Stream invoices',
          is_async: false,
          stream: true,
          permissions: [],
          rate_limit: null,
          operation_id: 'Billing.stream_invoices',
          path_params: [],
          query_params: [],
          has_body: false,
          request_required: false,
          success_status: '200',
        },
      },
      schemas: {
        input: {
          BillingCreateInput: { schema: 'BillingCreateInput', schema_type: 'body' },
        },
        output: {
          BillingResponse: { schema: 'BillingResponse', schema_type: 'response' },
        },
      },
      stack_ids: ['demo_exhaustive:Billing'],
      endpoint_ids: ['Billing.get_invoice', 'Billing.create_invoice', 'Billing.bulk_create_invoice', 'Billing.stream_invoices'],
    },
    'demo_exhaustive:Diagnostics': {
      id: 'demo_exhaustive:Diagnostics',
      name: 'Diagnostics',
      summary: 'Diagnostics transport endpoints.',
      description: 'Non model-backed diagnostics surface.',
      module: 'demo_exhaustive',
      table_name: 'diagnostics',
      kind: 'surface',
      plugin_name: null,
      fields: [{ name: 'id', type: 'string', required: true, default: null, constraints: {} }],
      indexes: [],
      enums: {},
      namespaces: {},
      routes: {},
      schemas: { input: {}, output: {} },
      stack_ids: ['demo_exhaustive:Diagnostics'],
      endpoint_ids: ['Diagnostics.ping', 'Diagnostics.lookup'],
    },
  },
  stacks: {
    'demo_exhaustive:User': {
      id: 'demo_exhaustive:User',
      export_name: 'User',
      summary: 'User operations.',
      description: 'Public and admin-facing user endpoints.',
      module: 'demo_exhaustive',
      kind: 'stack',
      method_count: 2,
      primary_model_id: 'demo_exhaustive:User',
      model_ids: ['demo_exhaustive:User'],
      plugin_application_ids: [],
      surface_ids: [],
      endpoint_ids: ['User.list_users', 'User.get_user'],
    },
    'demo_exhaustive:Workspace': {
      id: 'demo_exhaustive:Workspace',
      export_name: 'Workspace',
      summary: 'Workspace operations.',
      description: 'Workspace read/write endpoints.',
      module: 'demo_exhaustive',
      kind: 'stack',
      method_count: 1,
      primary_model_id: 'demo_exhaustive:Workspace',
      model_ids: ['demo_exhaustive:Workspace'],
      plugin_application_ids: [],
      surface_ids: [],
      endpoint_ids: ['Workspace.get_workspace'],
    },
    'demo_exhaustive:Billing': {
      id: 'demo_exhaustive:Billing',
      export_name: 'Billing',
      summary: 'Billing operations.',
      description: 'Billing and invoice management endpoints.',
      module: 'demo_exhaustive',
      kind: 'stack',
      method_count: 4,
      primary_model_id: 'demo_exhaustive:Billing',
      model_ids: ['demo_exhaustive:Billing'],
      plugin_application_ids: [],
      surface_ids: [],
      endpoint_ids: ['Billing.get_invoice', 'Billing.create_invoice', 'Billing.bulk_create_invoice', 'Billing.stream_invoices'],
    },
    'demo_exhaustive:Diagnostics': {
      id: 'demo_exhaustive:Diagnostics',
      export_name: 'Diagnostics',
      summary: 'Diagnostics operations.',
      description: 'Transport fallback endpoints.',
      module: 'demo_exhaustive',
      kind: 'stack',
      method_count: 2,
      primary_model_id: 'demo_exhaustive:Diagnostics',
      model_ids: ['demo_exhaustive:Diagnostics'],
      plugin_application_ids: [],
      surface_ids: [],
      endpoint_ids: ['Diagnostics.ping', 'Diagnostics.lookup'],
    },
  },
}

populateExhaustiveTopology(EXHAUSTIVE_ARTIFACT)

const DEMO_ARTIFACTS: Record<DemoArtifactId, DemoArtifactDefinition> = {
  exhaustive: {
    label: 'Exhaustive Scenarios',
    description: 'CRUD, explicit collection, SSE, and diagnostics endpoints.',
    artifacts: EXHAUSTIVE_ARTIFACT,
  },
}

export function listDemoArtifacts(): Array<{ id: DemoArtifactId; label: string; description: string }> {
  return (Object.keys(DEMO_ARTIFACTS) as DemoArtifactId[]).map((id) => ({
    id,
    label: DEMO_ARTIFACTS[id].label,
    description: DEMO_ARTIFACTS[id].description,
  }))
}

export function getDemoArtifact(id: DemoArtifactId): DevtoolsViewV5 {
  return JSON.parse(JSON.stringify(DEMO_ARTIFACTS[id].artifacts)) as DevtoolsViewV5
}
