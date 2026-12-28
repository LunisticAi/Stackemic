import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { StackPanel } from '../src/components/StackPanel'
import { getDemoArtifact } from '../src/mockArtifacts'
import { buildNavigationTree } from '../src/navigationTree'

describe('StackPanel', () => {
  it('renders exact authored paths, adapter topology, plugins, and composition metadata', () => {
    const artifact = getDemoArtifact('exhaustive')
    const stackNode = buildNavigationTree(artifact).find(
      (node) => node.id === 'stack:demo_exhaustive:Billing',
    )
    const html = renderToStaticMarkup(
      <StackPanel
        artifacts={artifact}
        stackId="demo_exhaustive:Billing"
        stackNode={stackNode!}
        onOpenEndpoint={() => {}}
      />,
    )

    expect(html).toContain('Billing')
    expect(html).toContain('Primary model')
    expect(html).toContain('Exact path inventory')
    expect(html).toContain('/api/invoices/create')
    expect(html).toContain('/api/invoices/bulk_create')
    expect(html).toContain('Create invoice')
    expect(html).toContain('Bulk create invoices')
    expect(html).toContain('Application-scoped plugin applications')
    expect(html).toContain('Stack-scoped plugin applications')
    expect(html).toContain('FastMCPPlugin')
    expect(html).toContain('Compiled endpoint ids')
    expect(html).toContain('Composition')
    expect(html).not.toContain('Compiled endpoint health')
    expect(html).not.toContain('route-variant-badge')
  })
})
