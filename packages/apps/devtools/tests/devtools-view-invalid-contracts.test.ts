/* eslint-disable @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access, @typescript-eslint/no-unsafe-call -- invalid-contract cases mutate arbitrary JSON documents on purpose */
import { describe, expect, it } from 'vitest'

import { assertAdapterDocument, adapterDocumentationId } from '../src/adapterDocumentation'
import { assertDevtoolsViewV5 } from '../src/devtoolsView'
import { getDemoArtifact } from '../src/mockArtifacts'

function getExposureCopies(artifact: ReturnType<typeof getDemoArtifact>, endpointId: string, outputName: string) {
  const endpoint = artifact.endpoints[endpointId]
  const local = endpoint.adapter_exposure[outputName]
  const indexed = artifact.endpoint_exposure[endpointId][outputName]
  return { endpoint, local, indexed }
}

describe('DevTools V5 endpoint contract', () => {
  it('accepts strict adapter envelopes with native schema references and boolean schemas', () => {
    const output = 'fastmcp'
    const surfaceName = 'primary'
    const surfaceId = adapterDocumentationId(output, surfaceName)
    const routeId = 'Billing.create_invoice'
    const entityId = adapterDocumentationId(output, surfaceName, 'mcp.tool', 'create_invoice')
    const document = {
      version: 1,
      output_name: output,
      adapter_name: output,
      title: 'FastMCP',
      description: 'Managed MCP surface.',
      status: 'configured',
      catalog_scope: 'managed',
      packages: [{ distribution: 'fastmcp', version_specifier: '>=3' }],
      requirements: [],
      surfaces: [{
        id: surfaceId,
        name: surfaceName,
        interface: 'mcp',
        description: 'Primary server.',
        status: 'configured',
        transports: [{ kind: 'streamable-http', path: null, url_template: '{base_url}/mcp', command_template: null }],
        requirements: [],
        entity_ids: [entityId],
      }],
      entities: [{
        id: entityId,
        surface_id: surfaceId,
        route_id: routeId,
        kind: 'mcp.tool',
        origin: 'endpoint',
        name: 'create_invoice',
        title: null,
        description: 'Create invoice.',
        enabled: true,
        requirements: [],
        input_schema: { $ref: '#/components/schemas/InvoiceInput' },
        output_schema: false,
        schema_source: 'native',
        native_contract: { name: 'create_invoice', inputSchema: { $ref: '#/components/schemas/InvoiceInput' } },
        examples: [],
      }],
    }

    expect(() => assertAdapterDocument(document, output, output, { [routeId]: 'Billing' }, new Set())).not.toThrow()
  })

  it.each([
    ['output ownership', (document: Record<string, any>) => { document.output_name = 'starlette' }],
    ['duplicate surface references', (document: Record<string, any>) => { document.surfaces[0].entity_ids.push(document.entities[0].id) }],
    ['unknown plugin references', (document: Record<string, any>) => { document.requirements = [{ id: 'p', kind: 'plugin', title: 'Plugin', description: '', required: true, status: 'unknown', evidence: null, remediation: null, plugin_ids: ['missing'] }] }],
    ['unknown endpoint routes', (document: Record<string, any>) => { document.entities[0].route_id = 'missing' }],
    ['invalid MCP output schemas', (document: Record<string, any>) => { document.entities[0].native_contract.outputSchema = 'text' }],
    ['non-JSON object instances', (document: Record<string, any>) => { document.entities[0].native_contract.extra = new Date() }],
    ['symbol keys', (document: Record<string, any>) => { Object.defineProperty(document.entities[0].native_contract, Symbol('hidden'), { value: true }) }],
  ])('rejects adapter documents with invalid %s', (_caseName, mutate) => {
    const output = 'fastmcp'
    const surfaceName = 'primary'
    const surfaceId = adapterDocumentationId(output, surfaceName)
    const entityId = adapterDocumentationId(output, surfaceName, 'mcp.tool', 'create_invoice')
    const document: Record<string, any> = {
      version: 1, output_name: output, adapter_name: output, title: 'FastMCP', description: '',
      status: 'configured', catalog_scope: 'managed', packages: [], requirements: [],
      surfaces: [{ id: surfaceId, name: surfaceName, interface: 'mcp', description: '', status: 'configured', transports: [], requirements: [], entity_ids: [entityId] }],
      entities: [{ id: entityId, surface_id: surfaceId, route_id: 'Billing.create_invoice', kind: 'mcp.tool', origin: 'endpoint', name: 'create_invoice', title: null, description: '', enabled: true, requirements: [], input_schema: null, output_schema: null, schema_source: 'none', native_contract: { name: 'create_invoice', inputSchema: true }, examples: [] }],
    }
    mutate(document)
    expect(() => assertAdapterDocument(document, output, output, { 'Billing.create_invoice': 'Billing' }, new Set())).toThrow('Invalid adapter documentation')
  })

  it('accepts authored endpoint metadata without inferred-mode projections', () => {
    const artifact = getDemoArtifact('exhaustive')
    expect(() => assertDevtoolsViewV5(artifact)).not.toThrow()

    const endpoint = artifact.endpoints['Billing.bulk_create_invoice'] as unknown as Record<string, unknown>
    expect(endpoint).not.toHaveProperty('route_variant')
    expect(endpoint).not.toHaveProperty('database_operations')
    expect(endpoint).not.toHaveProperty('active')
    expect(endpoint).not.toHaveProperty('inactive_reason_codes')
    expect(endpoint).not.toHaveProperty('validation')
  })

  it('requires plugin runtime state and diagnostics projections', () => {
    const artifact = getDemoArtifact('exhaustive') as unknown as Record<string, unknown>
    delete artifact.plugin_states

    expect(() => assertDevtoolsViewV5(artifact)).toThrow('Missing plugin_states')

    const valid = getDemoArtifact('exhaustive') as unknown as Record<string, unknown>
    delete valid.plugin_diagnostics
    expect(() => assertDevtoolsViewV5(valid)).toThrow('Missing plugin_diagnostics')
  })

  const invalidAdapterCounts = ['route_count', 'visible_route_count', 'exposure_count', 'entity_count', 'visible_entity_count']
    .flatMap((field) => [-1, 1.5, Number.NaN].map((count) => [field, count] as const))
  it.each(invalidAdapterCounts)('rejects invalid adapter count %s=%s', (field, count) => {
    const artifact = getDemoArtifact('exhaustive') as unknown as Record<string, any>
    artifact.adapters.starlette[field] = count
    expect(() => assertDevtoolsViewV5(artifact)).toThrow(`Adapter ${field} invalid: starlette`)
  })

  it.each(['routes', 'schemas'])('rejects models missing %s before rendering', (field) => {
    const artifact = getDemoArtifact('exhaustive')
    const model = artifact.models['demo_exhaustive:Billing'] as unknown as Record<string, unknown>
    delete model[field]

    expect(() => assertDevtoolsViewV5(artifact)).toThrow(`Model ${field} invalid: demo_exhaustive:Billing`)
  })

  it('rejects malformed ordinary endpoint contracts', () => {
    const artifact = getDemoArtifact('exhaustive') as unknown as Record<string, unknown>
    const endpoints = artifact.endpoints as Record<string, Record<string, unknown>>
    endpoints['Billing.create_invoice'].snippets = { javascript: 1, python: 'ok' }

    expect(() => assertDevtoolsViewV5(artifact)).toThrow('Endpoint snippets invalid: Billing.create_invoice')
  })

  it('rejects malformed adapter transport metadata', () => {
    const artifact = getDemoArtifact('exhaustive') as unknown as Record<string, unknown>
    const endpoints = artifact.endpoints as Record<string, Record<string, unknown>>
    const exposure = endpoints['Billing.create_invoice'].adapter_exposure as Record<string, Array<Record<string, unknown>>>
    exposure.starlette[0].transport = 'sse'
    const indexed = artifact.endpoint_exposure as Record<string, Record<string, Array<Record<string, unknown>>>>
    indexed['Billing.create_invoice'].starlette[0].transport = 'sse'

    expect(() => assertDevtoolsViewV5(artifact)).toThrow('Adapter exposure transport invalid: Billing.create_invoice.starlette.0')
  })

  it('allows invisible exposures without documentation entity references', () => {
    const artifact = getDemoArtifact('exhaustive')
    const { local } = getExposureCopies(artifact, 'Billing.create_invoice', 'fastmcp')
    const invisible = structuredClone(local.find((item) => item.kind === 'tool')!)
    invisible.visible = false
    invisible.name = 'hidden_internal_tool'
    delete invisible.metadata.documentation_entity_id
    local.push(invisible)
    artifact.endpoint_exposure['Billing.create_invoice'].fastmcp.push(structuredClone(invisible))

    expect(() => assertDevtoolsViewV5(artifact)).not.toThrow()
  })

  it('checks exposure names against documented native identity', () => {
    const artifact = getDemoArtifact('exhaustive')
    const { local, indexed } = getExposureCopies(artifact, 'Billing.create_invoice', 'fastmcp')
    const changeName = (exposures: typeof local) => {
      exposures.find((item) => item.kind === 'tool')!.name = 'wrong_tool_name'
    }
    changeName(local)
    changeName(indexed)

    expect(() => assertDevtoolsViewV5(artifact)).toThrow('Endpoint exposure native identity invalid: Billing.create_invoice.fastmcp.')
  })

  it('requires complete equality between grouped and indexed exposures', () => {
    const artifact = getDemoArtifact('exhaustive')
    const { local } = getExposureCopies(artifact, 'Billing.create_invoice', 'fastmcp')
    artifact.endpoint_exposure['Billing.create_invoice'].fastmcp = structuredClone(local)
    artifact.endpoint_exposure['Billing.create_invoice'].fastmcp[0].surface_name = 'other-surface'

    expect(() => assertDevtoolsViewV5(artifact)).toThrow('Endpoint exposure index differs from endpoint: Billing.create_invoice.fastmcp')
  })

  it('rejects duplicate exposures in grouped and indexed projections', () => {
    const artifact = getDemoArtifact('exhaustive')
    const { local } = getExposureCopies(artifact, 'Billing.create_invoice', 'fastmcp')
    const duplicate = structuredClone(local[0])
    local.push(duplicate)
    artifact.endpoint_exposure['Billing.create_invoice'].fastmcp.push(structuredClone(duplicate))

    expect(() => assertDevtoolsViewV5(artifact)).toThrow('Endpoint exposure has duplicates: Billing.create_invoice.fastmcp')
  })
})
