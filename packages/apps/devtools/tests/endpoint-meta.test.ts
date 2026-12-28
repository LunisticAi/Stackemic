import { describe, expect, it } from 'vitest'

import { assertDevtoolsViewV5, validateDevtoolsView } from '../src/devtoolsView'
import { getDemoArtifact } from '../src/mockArtifacts'
import { buildNavigationTree } from '../src/navigationTree'
import { childRecord, cloneAsMutableRecord, type MutableRecord } from './mutableRecord'

function mutableEndpoint(view: MutableRecord, endpointId: string): MutableRecord {
  return childRecord(childRecord(view, 'endpoints'), endpointId)
}

describe('Devtools view contract assertions', () => {
  it('accepts a valid v5 runtime payload', () => {
    const payload = getDemoArtifact('exhaustive')

    expect(validateDevtoolsView(payload)).toBe(true)
    expect(() => assertDevtoolsViewV5(payload)).not.toThrow()
    expect(payload.version).toBe(5)
    expect(payload.source_artifacts_version).toBe(3)
    expect(payload.primary_adapter_output).toBe('starlette')
    expect(payload.adapters).toHaveProperty('starlette')
    expect(payload.adapters).toHaveProperty('fastmcp')
    expect(payload.plugins).toHaveProperty('app:app:fastmcp:default')
    expect(payload.endpoints['Billing.create_invoice'].stack_id).toBe('demo_exhaustive:Billing')
    expect(payload.endpoints['Billing.create_invoice'].method_name).toBe('create')
    const endpoint = payload.endpoints['Billing.create_invoice']
    const tool = payload.adapter_documents.fastmcp.entities.find(
      (entity) => entity.kind === 'mcp.tool' && entity.route_id === endpoint.id,
    )
    const toolExposure = payload.endpoint_exposure[endpoint.id].fastmcp.find(
      (exposure) => exposure.kind === 'tool',
    )
    expect(payload.adapter_documents.starlette.entities.length).toBeGreaterThan(0)
    expect(payload.adapter_documents.fastmcp.entities.length).toBeGreaterThan(0)
    expect(endpoint.adapter_exposure.starlette.some((exposure) => exposure.output_name === 'starlette')).toBe(true)
    expect(tool).toBeDefined()
    expect(toolExposure).toBeDefined()
    if (!tool || !toolExposure) throw new Error('Expected canonical FastMCP tool documentation.')
    expect(endpoint.adapter_entity_ids.fastmcp).toContain(tool.id)
    expect(toolExposure.metadata.documentation_entity_id).toBe(tool.id)
    expect(payload.models['demo_exhaustive:Billing'].fields.length).toBeGreaterThan(0)
    expect(payload.stacks['demo_exhaustive:Billing'].endpoint_ids.length).toBeGreaterThan(0)
    expect(payload.stacks['demo_exhaustive:Billing'].plugin_application_ids).toContain(
      'stack:demo_exhaustive:Billing:fastmcp:default',
    )
    expect(payload.endpoints['Billing.create_invoice']).toHaveProperty('request_schema_resolved')
    expect(payload.endpoints['Billing.create_invoice']).toHaveProperty('response_schema_resolved')
    expect(payload.models['demo_exhaustive:Billing']).toHaveProperty('plugin_name')
    expect(payload.models['demo_exhaustive:Billing']).toHaveProperty('routes')
    expect(payload.models['demo_exhaustive:Billing']).toHaveProperty('schemas')
    expect(payload.stacks['demo_exhaustive:Billing']).toHaveProperty('kind')
    expect(payload.stacks['demo_exhaustive:Billing']).toHaveProperty('plugin_application_ids')
    expect(payload.stacks['demo_exhaustive:Billing']).toHaveProperty('surface_ids')
  })

  it('narrows generated runtime data into the UI navigation contract', () => {
    const generatedPayload: unknown = getDemoArtifact('exhaustive')

    assertDevtoolsViewV5(generatedPayload)
    const navigation = buildNavigationTree(generatedPayload)

    expect(navigation.length).toBeGreaterThan(0)
    expect(navigation.every((node) => node.type === 'stack')).toBe(true)
    expect(navigation.flatMap((node) => node.children ?? []).length).toBeGreaterThan(0)
  })

  it('rejects invalid generated payload versions', () => {
    const payload = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    payload.version = 2

    expect(validateDevtoolsView(payload)).toBe(false)
    expect(() => assertDevtoolsViewV5(payload)).toThrow('Unsupported DevTools view version: 2')
  })

  it('rejects a DevTools view compiled from an unsupported generated-client schema', () => {
    const payload = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    payload.source_artifacts_version = 2

    expect(validateDevtoolsView(payload)).toBe(false)
    expect(() => assertDevtoolsViewV5(payload)).toThrow('Unsupported source_artifacts_version: 2')
  })

  it('rejects endpoints missing resolved schema fields', () => {
    const payload = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    delete mutableEndpoint(payload, 'Billing.create_invoice').request_schema_resolved

    expect(validateDevtoolsView(payload)).toBe(false)
    expect(() => assertDevtoolsViewV5(payload)).toThrow(
      'Endpoint missing request_schema_resolved: Billing.create_invoice',
    )
  })

  it('accepts stack-direct endpoints with null model ownership and explicit source provenance', () => {
    const payload = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    const endpoint = mutableEndpoint(payload, 'Billing.create_invoice')
    endpoint.model_id = null
    endpoint.source_model_id = 'demo_exhaustive:Billing'

    expect(validateDevtoolsView(payload)).toBe(true)
    expect(() => assertDevtoolsViewV5(payload)).not.toThrow()
  })
})
