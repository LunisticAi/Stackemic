import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { EndpointTransportBadges } from '../src/components/EndpointTransportBadges'

describe('EndpointTransportBadges', () => {
  it('renders adapter transport and HTTP method without route-variant UI', () => {
    const html = renderToStaticMarkup(
      <EndpointTransportBadges
        method="POST"
        adapterExposure={{
          starlette: [{
            route_id: 'Billing.create_invoice',
            output_name: 'starlette',
            adapter_name: 'starlette',
            surface_name: 'default',
            transport: 'http',
            visible: true,
            kind: 'route',
            name: 'create_invoice',
            tags: [],
            description: null,
            metadata: {},
          }],
        }}
      />,
    )

    expect(html).toContain('HTTP')
    expect(html).toContain('POST')
    expect(html).not.toContain('route-variant')
    expect(html).not.toContain('inferred')
  })

  it('renders explicit SSE transport when authored route is streaming', () => {
    const html = renderToStaticMarkup(<EndpointTransportBadges method="GET" stream />)

    expect(html).toContain('SSE')
    expect(html).toContain('GET')
  })
})
