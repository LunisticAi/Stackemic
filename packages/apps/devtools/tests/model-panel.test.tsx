import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { ModelPanel } from '../src/components/ModelPanel'
import { getDemoArtifact } from '../src/mockArtifacts'

describe('ModelPanel', () => {
  it('renders authored routes, schemas, fields, and composition metadata', () => {
    const artifact = getDemoArtifact('exhaustive')
    const html = renderToStaticMarkup(
      <ModelPanel artifacts={artifact} modelId="demo_exhaustive:Billing" />,
    )

    expect(html).toContain('Billing')
    expect(html).toContain('Declared route surface')
    expect(html).toContain('Authored')
    expect(html).toContain('/api/invoices/create')
    expect(html).toContain('/api/invoices/bulk_create')
    expect(html).toContain('Related endpoints')
    expect(html).toContain('Schema bindings')
    expect(html).toContain('ix_billing_total')
    expect(html).toContain('workspace')
    expect(html).toContain('Composition')
    expect(html).toContain('Owning stack ids')
    expect(html).not.toContain('Compiled endpoint health')
    expect(html).not.toContain('route-variant-badge')
  })

  it('omits the declared-route section when the model has no route metadata', () => {
    const artifact = getDemoArtifact('exhaustive')
    const html = renderToStaticMarkup(
      <ModelPanel artifacts={artifact} modelId="demo_exhaustive:User" />,
    )

    expect(html).not.toContain('Declared route surface')
    expect(html).toContain('Related endpoints')
  })
})
