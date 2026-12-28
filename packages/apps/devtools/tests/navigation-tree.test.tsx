import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { NavigationTree } from '../src/components/NavigationTree'
import { getDemoArtifact } from '../src/mockArtifacts'
import { buildNavigationTree, type NavigationNode } from '../src/navigationTree'

function findGroup(nodes: NavigationNode[] | undefined, label: string): NavigationNode | undefined {
  for (const node of nodes || []) {
    if (node.type === 'endpoint_group' && node.label === label) return node
    const child = findGroup(node.children, label)
    if (child) return child
  }
  return undefined
}

describe('NavigationTree', () => {
  it('groups authored endpoints by model and path without inferred health or variant state', () => {
    const artifact = getDemoArtifact('exhaustive')
    const tree = buildNavigationTree(artifact)
    const billingStack = tree.find((node) => node.stackId === 'demo_exhaustive:Billing')
    const billingModel = billingStack?.children?.find((node) => node.modelId === 'demo_exhaustive:Billing')
    const bulkGroup = findGroup(billingModel?.children, '/api/invoices/bulk_create')

    expect(billingStack?.endpointCount).toBe(4)
    expect(billingStack?.warningCount).toBe(0)
    expect(billingStack?.errorCount).toBe(0)
    expect(bulkGroup?.children?.map((node) => node.label)).toEqual(['POST /api/invoices/bulk_create'])
  })

  it('renders ordinary method/path badges with no inferred-mode labels', () => {
    const artifact = getDemoArtifact('exhaustive')
    const tree = buildNavigationTree(artifact)
    const html = renderToStaticMarkup(
      <NavigationTree artifacts={artifact} nodes={tree} selectedNodeId="endpoint:Billing.bulk_create_invoice" onSelect={() => {}} />,
    )

    expect(html).toContain('/api/invoices/bulk_create')
    expect(html).toContain('POST')
    expect(html).not.toContain('route-variant')
    expect(html).not.toContain('inferred')
    expect(html).not.toContain('endpoint errors')
    expect(html).not.toContain('endpoint warnings')
  })

  it('groups multiple authored HTTP methods on same exact path', () => {
    const artifact = getDemoArtifact('exhaustive')
    artifact.endpoints['Diagnostics.post_ping'] = {
      ...artifact.endpoints['Diagnostics.ping'],
      id: 'Diagnostics.post_ping',
      method: 'POST',
      method_name: 'post_ping',
    }
    artifact.models['demo_exhaustive:Diagnostics'].endpoint_ids.push('Diagnostics.post_ping')
    artifact.stacks['demo_exhaustive:Diagnostics'].endpoint_ids.push('Diagnostics.post_ping')

    const tree = buildNavigationTree(artifact)
    const group = findGroup(tree, '/api/diagnostics/ping')
    expect(group?.children?.map((node) => node.label)).toEqual([
      'GET /api/diagnostics/ping',
      'POST /api/diagnostics/ping',
    ])
  })
})
