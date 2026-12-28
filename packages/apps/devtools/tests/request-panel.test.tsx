import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot } from 'react-dom/client'
import { act } from 'react'
import { describe, expect, it } from 'vitest'

import { RequestPanel } from '../src/components/RequestPanel'
import { assertDevtoolsViewV5, type DevtoolsEndpoint, type DevtoolsViewV5 } from '../src/devtoolsView'
import type { AdapterDocument, AdapterEntity, AdapterRequirement } from '../src/adapterDocumentation'
import { getDemoArtifact } from '../src/mockArtifacts'

function demoView(): DevtoolsViewV5 {
  const artifact = getDemoArtifact('exhaustive')
  assertDevtoolsViewV5(artifact)
  return artifact
}

describe('RequestPanel', () => {
  it('renders grouped V5 endpoint exposures as transport badges', () => {
    const artifact = demoView()
    const routeId = 'Billing.create_invoice'
    const exposures = artifact.endpoints[routeId].adapter_exposure
    expect(Array.isArray(exposures)).toBe(false)
    expect(exposures.fastmcp.some((exposure) => exposure.kind === 'tool')).toBe(true)
    expect(exposures.fastmcp.some((exposure) => exposure.kind === 'prompt')).toBe(true)
    expect(exposures.starlette.some((exposure) => exposure.kind === 'route')).toBe(true)

    const html = renderToStaticMarkup(<RequestPanel artifacts={artifact} endpointId={routeId} />)

    expect(html).toContain('MCP tool')
    expect(html).toContain('MCP prompt')
    expect(html).toContain('HTTP')
  })

  it('renders authored endpoint schemas and snippets without generic adapter cards', () => {
    const artifact = demoView()
    const html = renderToStaticMarkup(<RequestPanel artifacts={artifact} endpointId="Billing.create_invoice" />)

    expect(html).toContain('Create invoice')
    expect(html).toContain('Request Schema (Resolved)')
    expect(html).toContain('Response Schema (Resolved)')
    expect(html).toContain('Code Snippets')
    expect(html).not.toContain('Starlette route')
    expect(html).not.toContain('FastMCP tool')
  })

  it('groups every endpoint entity by named surface and kind, preserving native schemas and requirements', async () => {
    const artifact = demoView()
    const firstId = '["fastmcp","orders","mcp.tool","create_invoice"]'
    const secondId = '["fastmcp","prompts","mcp.prompt","create_invoice"]'
    const requirement: AdapterRequirement = {
      id: 'auth-policy', kind: 'configuration', title: 'Authentication policy',
      description: 'Configure caller authentication before publishing this server.',
      required: true, status: 'unknown', evidence: null,
      remediation: 'Set an authentication policy.', plugin_ids: [],
    }
    const document: AdapterDocument = {
      version: 1, output_name: 'fastmcp', adapter_name: 'fastmcp', title: 'FastMCP',
      description: 'MCP server output.', status: 'configured', catalog_scope: 'managed',
      packages: [{ distribution: 'fastmcp', version_specifier: '>=2' }],
      requirements: [requirement],
      surfaces: [
        { id: '["fastmcp","orders"]', name: 'orders', interface: 'mcp',
          description: 'Orders server', status: 'configured', transports: [],
          requirements: [requirement], entity_ids: [firstId] },
        { id: '["fastmcp","prompts"]', name: 'prompts', interface: 'mcp',
          description: 'Prompt server', status: 'configured', transports: [],
          requirements: [], entity_ids: [secondId] },
      ],
      entities: [
        { id: firstId, surface_id: '["fastmcp","orders"]', route_id: 'Billing.create_invoice',
          kind: 'mcp.tool', origin: 'endpoint', name: 'create_invoice', title: 'Create invoice',
          description: 'Create one invoice.', enabled: true, requirements: [requirement],
          input_schema: { type: 'object', properties: { customer: { $ref: '#/components/schemas/Customer' } } },
          output_schema: null, schema_source: 'native',
          native_contract: { name: 'create_invoice', inputSchema: { type: 'object', properties: { customer: { $ref: '#/components/schemas/Customer' } } } }, examples: [] },
        { id: secondId, surface_id: '["fastmcp","prompts"]', route_id: 'Billing.create_invoice',
          kind: 'mcp.prompt', origin: 'endpoint', name: 'create_invoice', title: 'Invoice prompt',
          description: 'Prompt for invoice creation.', enabled: true, requirements: [],
          input_schema: null, output_schema: null, schema_source: 'none',
          native_contract: { name: 'create_invoice', arguments: [{ name: 'customer', required: true }] }, examples: [] },
      ],
    }
    const endpoint: DevtoolsEndpoint = {
      ...artifact.endpoints['Billing.create_invoice'],
      adapter_entity_ids: { fastmcp: [firstId, secondId] },
      adapter_exposure: { fastmcp: [] },
    }
    const semanticArtifact = {
      ...artifact,
      adapter_documents: { ...artifact.adapter_documents, fastmcp: document },
      endpoints: { ...artifact.endpoints, 'Billing.create_invoice': endpoint },
    }
    const container = globalThis.document.createElement('div')
    globalThis.document.body.appendChild(container)
    const root = createRoot(container)
    ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    await act(async () => { root.render(<RequestPanel artifacts={semanticArtifact} endpointId="Billing.create_invoice" />) })
    const fastMcpTab = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find((tab) => tab.textContent === 'FastMCP')
    await act(async () => { fastMcpTab!.click() })
    const entityButton = (title: string) => Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes(title) && button.hasAttribute('aria-pressed'))
    expect(entityButton('Create invoice')?.getAttribute('aria-pressed')).toBe('true')

    const withoutFirstEntity: DevtoolsViewV5 = {
      ...semanticArtifact,
      adapter_documents: { ...semanticArtifact.adapter_documents, fastmcp: { ...document, entities: [document.entities[1]] } },
      endpoints: { ...semanticArtifact.endpoints, 'Billing.create_invoice': { ...endpoint, adapter_entity_ids: { fastmcp: [secondId] } } },
    }
    await act(async () => { root.render(<RequestPanel artifacts={withoutFirstEntity} endpointId="Billing.create_invoice" />) })
    expect(entityButton('Invoice prompt')?.getAttribute('aria-pressed')).toBe('true')
    await act(async () => { root.render(<RequestPanel artifacts={semanticArtifact} endpointId="Billing.create_invoice" />) })
    expect(entityButton('Create invoice')?.getAttribute('aria-pressed')).toBe('false')
    expect(entityButton('Invoice prompt')?.getAttribute('aria-pressed')).toBe('true')
    await act(async () => { entityButton('Create invoice')!.click() })

    expect(container.textContent).toContain('Overview')
    expect(container.textContent).toContain('orders')
    expect(container.textContent).toContain('mcp.tool')
    expect(container.textContent).toContain('mcp.prompt')
    expect(container.textContent).toContain('prompts')
    expect(container.textContent).toContain('Authentication policy')
    expect(container.textContent).toContain('unknown')
    const surfaceTerm = Array.from(container.querySelectorAll('dt')).find((term) => term.textContent === 'Surface')
    expect(surfaceTerm?.nextElementSibling?.textContent).toBe('orders')
    const detailTabs = container.querySelector<HTMLElement>('[aria-label="create_invoice details"]')
    await act(async () => {
      Array.from(detailTabs!.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find((tab) => tab.textContent === 'inputs')!.click()
    })
    expect(container.textContent).toContain('#/components/schemas/Customer')

    const promptButton = entityButton('Invoice prompt')
    await act(async () => { promptButton!.click() })
    expect(promptButton?.getAttribute('aria-pressed')).toBe('true')
    const withoutPromptDocument = { ...document, entities: [document.entities[0]] }
    const withoutPrompt = {
      ...semanticArtifact,
      adapter_documents: { fastmcp: withoutPromptDocument },
      endpoints: {
        ...semanticArtifact.endpoints,
        'Billing.create_invoice': { ...endpoint, adapter_entity_ids: { fastmcp: [firstId] } },
      },
    } satisfies DevtoolsViewV5
    await act(async () => { root.render(<RequestPanel artifacts={withoutPrompt} endpointId="Billing.create_invoice" />) })
    const firstToolButton = Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes('Create invoice') && button.getAttribute('aria-pressed') !== null)
    expect(firstToolButton?.getAttribute('aria-pressed')).toBe('true')
    await act(async () => { root.render(<RequestPanel artifacts={semanticArtifact} endpointId="Billing.create_invoice" />) })
    const restoredPromptButton = Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes('Invoice prompt'))
    expect(restoredPromptButton?.getAttribute('aria-pressed')).toBe('false')
    await act(async () => { root.unmount() })
    container.remove()
  })

  it('keeps adapter tab selection stable when sibling outputs disappear and returns to Overview when selected output disappears', async () => {
    const artifact = demoView()
    const endpointId = 'Billing.create_invoice'
    const makeEntity = (output: string): AdapterEntity => ({
      id: `${output}:tool`, surface_id: `${output}:surface`, route_id: endpointId,
      kind: 'mcp.tool' as const, origin: 'endpoint' as const, name: `${output}_tool`, title: `${output} tool`,
      description: '', enabled: true, requirements: [], input_schema: null, output_schema: null,
      schema_source: 'none' as const, native_contract: { name: `${output}_tool` }, examples: [],
    })
    const makeDocument = (output: string): AdapterDocument => {
      const entity = makeEntity(output)
      return {
        version: 1, output_name: output, adapter_name: output, title: output.toUpperCase(), description: '',
        status: 'configured', catalog_scope: 'managed', packages: [], requirements: [], entities: [entity],
        surfaces: [{ id: entity.surface_id, name: `${output} surface`, interface: 'mcp', description: '',
          status: 'configured', requirements: [], entity_ids: [entity.id], transports: [] }],
      }
    }
    const alpha = makeDocument('alpha')
    const fastmcp = makeDocument('fastmcp')
    const zeta = makeDocument('zeta')
    const withDocuments = (documents: Record<string, AdapterDocument>): DevtoolsViewV5 => ({
      ...artifact,
      adapter_documents: { ...artifact.adapter_documents, ...documents },
      endpoints: {
        ...artifact.endpoints,
        [endpointId]: {
          ...artifact.endpoints[endpointId],
          adapter_entity_ids: Object.fromEntries(Object.entries(documents).map(([name, doc]) => [name, doc.entities.map((entity) => entity.id)])),
          adapter_exposure: {},
        },
      },
    })
    const container = globalThis.document.createElement('div')
    globalThis.document.body.appendChild(container)
    const root = createRoot(container)
    ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    await act(async () => { root.render(<RequestPanel artifacts={withDocuments({ alpha, fastmcp, zeta })} endpointId={endpointId} />) })
    const tablist = container.querySelector<HTMLElement>('[aria-label="POST /api/invoices/create views"]')!
    const getTab = (name: string) => Array.from(tablist.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find((tab) => tab.textContent === name)
    await act(async () => { getTab('FASTMCP')!.click() })
    await act(async () => { root.render(<RequestPanel artifacts={withDocuments({ fastmcp, zeta })} endpointId={endpointId} />) })
    expect(getTab('FASTMCP')?.getAttribute('aria-selected')).toBe('true')
    await act(async () => { root.render(<RequestPanel artifacts={withDocuments({ alpha, zeta })} endpointId={endpointId} />) })
    expect(getTab('Overview')?.getAttribute('aria-selected')).toBe('true')
    await act(async () => { root.unmount() })
    container.remove()
  })

  it('supports keyboard navigation across entity detail tabs', async () => {
    const artifact = demoView()
    const firstId = '["fastmcp","orders","mcp.tool","create_invoice"]'
    const requirement: AdapterRequirement = { id: 'ready', kind: 'capability', title: 'Ready', description: 'Configured.', required: false, status: 'satisfied', evidence: 'Enabled', remediation: null, plugin_ids: [] }
    const entity: AdapterEntity = {
      id: firstId, surface_id: '["fastmcp","orders"]', route_id: 'Billing.create_invoice',
      kind: 'mcp.tool', origin: 'endpoint', name: 'create_invoice', title: 'Create invoice',
      description: 'Create one invoice.', enabled: true, requirements: [requirement],
      input_schema: { type: 'object' }, output_schema: null, schema_source: 'native',
      native_contract: { name: 'create_invoice', inputSchema: { type: 'object' } }, examples: [],
    }
    const document: AdapterDocument = {
      version: 1, output_name: 'fastmcp', adapter_name: 'fastmcp', title: 'FastMCP', description: '',
      status: 'configured', catalog_scope: 'managed', packages: [], requirements: [],
      surfaces: [{ id: '["fastmcp","orders"]', name: 'orders', interface: 'mcp', description: '', status: 'configured', transports: [], requirements: [], entity_ids: [firstId] }],
      entities: [entity],
    }
    const endpoint: DevtoolsEndpoint = { ...artifact.endpoints['Billing.create_invoice'], adapter_entity_ids: { fastmcp: [firstId] }, adapter_exposure: { fastmcp: [] } }
    const semanticArtifact: DevtoolsViewV5 = { ...artifact, adapter_documents: { ...artifact.adapter_documents, fastmcp: document }, endpoints: { ...artifact.endpoints, 'Billing.create_invoice': endpoint } }
    const container = globalThis.document.createElement('div')
    globalThis.document.body.appendChild(container)
    const root = createRoot(container)
    ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    const css = (globalThis as typeof globalThis & { CSS?: { escape?: (value: string) => string } }).CSS
    if (!css?.escape) {
      Object.defineProperty(globalThis, 'CSS', {
        configurable: true,
        value: { ...css, escape: (value: string) => value.replace(/[^a-zA-Z0-9_-]/g, '\\$&') },
      })
    }
    await act(async () => { root.render(<RequestPanel artifacts={semanticArtifact} endpointId="Billing.create_invoice" />) })
    const adapterTab = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find((tab) => tab.textContent === 'FastMCP')
    await act(async () => { adapterTab!.click() })
    const detailTabs = container.querySelector<HTMLElement>('[aria-label="create_invoice details"]')
    const overviewTab = detailTabs?.querySelector<HTMLButtonElement>('[role="tab"]')
    await act(async () => {
      overviewTab!.focus()
      overviewTab!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    })
    expect(detailTabs?.querySelectorAll('[role="tab"]')[1]?.getAttribute('aria-selected')).toBe('true')
    expect(detailTabs?.querySelectorAll('[role="tab"]')[1]?.textContent).toBe('inputs')
    await act(async () => root.unmount())
    container.remove()
  })

  it('treats bulk-prefixed authored methods as ordinary endpoints', () => {
    const artifact = demoView()
    const html = renderToStaticMarkup(<RequestPanel artifacts={artifact} endpointId="Billing.bulk_create_invoice" />)

    expect(html).toContain('Bulk create invoices')
    expect(html).toContain('Explicit authored collection endpoint.')
    expect(html).toContain('"items"')
    expect(html).toContain('bulk_create')
    expect(html).not.toContain('Inactive reasons')
    expect(html).not.toContain('Simulation probe')
    expect(html).not.toContain('Database sequence')
    expect(html).not.toContain('inferred')
    expect(html).not.toContain('route variant')
  })

  it('keeps endpoint-owned startup services and source provenance', () => {
    const artifact = demoView()
    artifact.endpoints['Billing.create_invoice'] = {
      ...artifact.endpoints['Billing.create_invoice'],
      autostart: ['worker', 'metrics'],
      source_model_id: 'demo_exhaustive:Diagnostics',
    }

    const html = renderToStaticMarkup(<RequestPanel artifacts={artifact} endpointId="Billing.create_invoice" />)
    expect(html).toContain('Starts: worker, metrics')
    expect(html).toContain('Source: demo_exhaustive:Diagnostics')
  })

  it('renders no-input text for endpoints with no request contract', () => {
    const artifact = demoView()
    const html = renderToStaticMarkup(<RequestPanel artifacts={artifact} endpointId="Diagnostics.ping" />)

    expect(html).toContain('No request input.')
  })
})
