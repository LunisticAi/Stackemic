import { describe, expect, it } from 'vitest'

import { getDemoArtifact, listDemoArtifacts } from '../src/mockArtifacts'
import { assertDevtoolsViewV5 } from '../src/devtoolsView'

describe('mock artifact presets', () => {
  it('exposes a single exhaustive dataset', () => {
    expect(listDemoArtifacts().map((demo) => demo.id)).toEqual(['exhaustive'])
  })

  it('returns defensive clones from getDemoArtifact', () => {
    const first = getDemoArtifact('exhaustive')
    const second = getDemoArtifact('exhaustive')
    first.endpoints['User.list_users'].path = '/api/mutated'
    expect(second.endpoints['User.list_users'].path).toBe('/api/users')
  })

  it('publishes strict V3-derived authored endpoint metadata', () => {
    const demo = getDemoArtifact('exhaustive')
    assertDevtoolsViewV5(demo)

    expect(demo.version).toBe(5)
    expect(demo.source_artifacts_version).toBe(3)
    expect(demo.primary_adapter_output).toBe('starlette')
    expect(demo.plugins['app:app:fastmcp:default'].options.auth).toBe('inherit')
    expect(demo.adapter_documents.fastmcp.surfaces.map((surface) => surface.name).sort()).toEqual(['billing', 'operations'])
    expect(demo.plugins).toHaveProperty('stack:demo_exhaustive:Billing:fastmcp:default')
    expect(demo.endpoints['Billing.bulk_create_invoice'].description).toBe(
      'Explicit authored collection endpoint.',
    )
    expect(demo.endpoints['Billing.stream_invoices'].method_name).toBe('stream_list')

    for (const endpoint of Object.values(demo.endpoints)) {
      expect(endpoint).not.toHaveProperty('active')
      expect(endpoint).not.toHaveProperty('inactive_reason_codes')
      expect(endpoint).not.toHaveProperty('database_operations')
      expect(endpoint).not.toHaveProperty('route_variant')
    }
    for (const stack of Object.values(demo.stacks)) {
      expect(stack).not.toHaveProperty('inactive_endpoint_count')
    }
  })
})
