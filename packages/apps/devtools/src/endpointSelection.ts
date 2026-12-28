import type { NavigationNode } from './navigationTree'

export function selectInitialNodeId(nodes: NavigationNode[]): string | null {
  if (nodes.length === 0) return null
  const stacks = nodes.filter((node) => node.type === 'stack')
  if (!stacks.length) return nodes[0]?.id ?? null

  stacks.sort((left, right) => {
    const scoreLeft = left.endpointCount + left.modelCount
    const scoreRight = right.endpointCount + right.modelCount
    if (scoreRight !== scoreLeft) return scoreRight - scoreLeft
    return left.id.localeCompare(right.id)
  })
  return stacks[0]?.id ?? null
}
