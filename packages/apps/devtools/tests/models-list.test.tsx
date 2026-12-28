import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { NavigationTree } from '../src/components/NavigationTree'
import { buildNavigationTree, type NavigationNode } from '../src/navigationTree'
import { getDemoArtifact } from '../src/mockArtifacts'

function findEndpointGroupByLabel(
  nodes: NavigationNode[] | undefined,
  label: string,
): NavigationNode | null {
  for (const node of nodes || []) {
    if (node.type === 'endpoint_group' && node.label === label) return node
    const child = findEndpointGroupByLabel(node.children, label)
    if (child) return child
  }
  return null
}

describe('navigation tree coverage replacing legacy ModelsList', () => {
  it('renders model groups with nested endpoints instead of flat peer lists', () => {
    const artifact = getDemoArtifact('exhaustive')
    const tree = buildNavigationTree(artifact)
    const billingModel = tree
      .find((node) => node.stackId === 'demo_exhaustive:Billing')
      ?.children?.find((node) => node.type === 'model' && node.modelId === 'demo_exhaustive:Billing')
    const createGroup = findEndpointGroupByLabel(billingModel?.children, '/api/invoices/create')
    const html = renderToStaticMarkup(
      <NavigationTree
        artifacts={artifact}
        nodes={tree}
        selectedNodeId="model:demo_exhaustive:Billing"
        onSelect={() => {}}
      />,
    )

    expect(billingModel?.children?.map((node) => node.label)).toEqual([
      '/api/invoices/{invoice_id}',
      '/api/invoices/bulk_create',
      '/api/invoices/create',
      '/api/invoices/stream',
    ])
    expect(createGroup?.children?.map((node) => node.endpointId)).toEqual([
      'Billing.create_invoice',
    ])
    expect(html).toContain('Stacks')
    expect(html).toContain('Billing')
    expect(html).toContain('model · 4 endpoints')
    expect(html).toContain('/api/invoices/create')
    expect(html).toContain('1 routes')
  })
})
