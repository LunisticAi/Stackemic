import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { AdapterTopologySection } from '../src/components/AdapterTopologySection'
import { AdaptersPanel } from '../src/components/AdaptersPanel'
import { getDemoArtifact } from '../src/mockArtifacts'

describe('AdapterTopologySection', () => {
  it('renders compact output summaries and links to adapter inspection', () => {
    const artifact = getDemoArtifact('exhaustive')
    const onOpenAdapters = vi.fn()
    artifact.adapters.runtime = {
      output_name: 'runtime', adapter_name: 'RuntimeASGIAdapter', kind: 'asgi', is_primary: false,
      route_count: 0, visible_route_count: 0, exposure_count: 0, entity_count: 0, visible_entity_count: 0,
      transports: [], metadata: { internal: true, purpose: 'adapter-host' },
    }
    const html = renderToStaticMarkup(
      <AdapterTopologySection artifacts={artifact} onOpenAdapters={onOpenAdapters} />,
    )

    expect(html).toContain('Adapter outputs')
    expect(html).toContain('visible')
    expect(html).toContain('View adapter documentation')
    expect(html).toContain('Internal')
    expect(html).not.toContain('FastMCP transport docs')
    expect(html).not.toContain('auth=inherit')
  })

  it('resolves only safe transport links against runtime origin', () => {
    const document = {
      version: 1, output_name: 'mcp', adapter_name: 'MCP', title: 'MCP', description: '',
      status: 'configured', catalog_scope: 'managed', packages: [], requirements: [], entities: [],
      surfaces: [{ id: '["mcp","default"]', name: 'default', interface: 'mcp', description: '',
        status: 'configured', requirements: [], entity_ids: [], transports: [
          { kind: 'streamable-http', path: '/actual/mcp', url_template: '{base_url}/template/mcp', command_template: null },
          { kind: 'http', path: null, url_template: '{base_url}/openapi', command_template: null },
          { kind: 'http', path: null, url_template: 'https://runtime.example/{unresolved}/docs', command_template: null },
          { kind: 'http', path: 'javascript:alert(1)', url_template: null, command_template: null },
        ] }],
    }
    const html = renderToStaticMarkup(
      <AdaptersPanel
        documents={{ mcp: document as never }}
        selectedOutputName="mcp"
        selectedEntityId={null}
        runtimeOrigin="https://runtime.example/base"
        onSelectOutput={() => {}}
        onSelectEntity={() => {}}
      />,
    )

    expect(html).toContain('href="https://runtime.example/actual/mcp"')
    expect(html).toContain('href="https://runtime.example/openapi"')
    expect(html).toContain('https://runtime.example/{unresolved}/docs')
    expect(html).not.toContain('%7Bunresolved%7D')
    expect(html).not.toContain('href="javascript:alert(1)"')
  })
})
