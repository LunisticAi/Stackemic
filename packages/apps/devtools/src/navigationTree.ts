import type { DevtoolsEndpoint, DevtoolsModel, DevtoolsViewV5 } from './devtoolsView'

export type NavigationNodeType = 'stack' | 'endpoint' | 'endpoint_group' | 'model'

export type NavigationNode = {
  id: string
  type: NavigationNodeType
  label: string
  sortLabel?: string
  stackId: string
  endpointId?: string
  modelId?: string
  path?: string
  methodName?: string
  groupPath?: string
  endpointCount: number
  modelCount: number
  warningCount: number
  errorCount: number
  children?: NavigationNode[]
}

function formatEndpointLabel(endpoint: DevtoolsEndpoint): string {
  return `${endpoint.method} ${endpoint.path}`
}

function resolveModelLabel(model: DevtoolsModel): string {
  return model.name || model.id
}

function compareNodes(left: NavigationNode, right: NavigationNode): number {
  const leftKey = left.sortLabel || left.label
  const rightKey = right.sortLabel || right.label
  return leftKey.localeCompare(rightKey) || left.id.localeCompare(right.id)
}

function endpointStatusCounts(endpoint: DevtoolsEndpoint): Pick<NavigationNode, 'warningCount' | 'errorCount'> {
  void endpoint
  return { warningCount: 0, errorCount: 0 }
}

function normalizeEndpointPath(path: string): string {
  const trimmed = path.trim()
  if (!trimmed || trimmed === '/') return '/'
  return trimmed.length > 1 ? trimmed.replace(/\/+$/, '') : trimmed
}

function createEndpointNode(endpoint: DevtoolsEndpoint, stackId: string, modelId?: string): NavigationNode {
  const counts = endpointStatusCounts(endpoint)
  const label = formatEndpointLabel(endpoint)
  const path = normalizeEndpointPath(endpoint.path)
  return {
    id: `endpoint:${endpoint.id}`,
    type: 'endpoint',
    label,
    sortLabel: label,
    stackId,
    endpointId: endpoint.id,
    modelId,
    path,
    methodName: endpoint.method_name,
    groupPath: path,
    endpointCount: 1,
    modelCount: 0,
    warningCount: counts.warningCount,
    errorCount: counts.errorCount,
  }
}

function createEndpointGroupNode(
  groupPath: string,
  children: NavigationNode[],
  stackId: string,
  modelId?: string,
): NavigationNode {
  const sortedChildren = [...children].sort((left, right) => {
    const leftIsRootEndpoint = left.type === 'endpoint' && left.path === groupPath
    const rightIsRootEndpoint = right.type === 'endpoint' && right.path === groupPath
    if (leftIsRootEndpoint !== rightIsRootEndpoint) {
      return leftIsRootEndpoint ? -1 : 1
    }
    return compareNodes(left, right)
  })
  return {
    id: `endpoint-group:${stackId}:${modelId || 'direct'}:${groupPath}`,
    type: 'endpoint_group',
    label: groupPath,
    sortLabel: groupPath,
    stackId,
    modelId,
    groupPath,
    endpointCount: sortedChildren.reduce((count, child) => count + child.endpointCount, 0),
    modelCount: 0,
    warningCount: sortedChildren.reduce((count, child) => count + child.warningCount, 0),
    errorCount: sortedChildren.reduce((count, child) => count + child.errorCount, 0),
    children: sortedChildren,
  }
}

function buildEndpointNodes(endpoints: DevtoolsEndpoint[], stackId: string, ownerModelId?: string): NavigationNode[] {
  const endpointNodes = endpoints.map((endpoint) =>
    createEndpointNode(endpoint, stackId, ownerModelId),
  )
  const groupedByExactPath = new Map<string, NavigationNode[]>()

  for (const node of endpointNodes) {
    const path = node.path || '/'
    const siblings = groupedByExactPath.get(path)
    if (siblings) siblings.push(node)
    else groupedByExactPath.set(path, [node])
  }

  return Array.from(groupedByExactPath.entries())
    .map(([groupPath, children]) => createEndpointGroupNode(groupPath, children, stackId, ownerModelId))
    .sort(compareNodes)
}

export function buildNavigationTree(artifacts: DevtoolsViewV5): NavigationNode[] {
  return Object.values(artifacts.stacks)
    .sort((a, b) => a.export_name.localeCompare(b.export_name))
    .map((stack) => {
      const stackModelIds = stack.model_ids.filter((modelId) => artifacts.models[modelId])
      const stackModelIdSet = new Set(stackModelIds)
      const stackEndpoints = stack.endpoint_ids
        .map((endpointId) => artifacts.endpoints[endpointId])
        .filter((endpoint): endpoint is DevtoolsEndpoint => Boolean(endpoint))
      const modelEndpointsById = new Map<string, DevtoolsEndpoint[]>(
        stackModelIds.map((modelId) => [modelId, []]),
      )
      const directEndpoints: DevtoolsEndpoint[] = []

      for (const endpoint of stackEndpoints) {
        const ownerModelId = endpoint.model_id || undefined
        if (ownerModelId && stackModelIdSet.has(ownerModelId)) {
          modelEndpointsById.get(ownerModelId)?.push(endpoint)
        } else {
          directEndpoints.push(endpoint)
        }
      }

      const directEndpointChildren = buildEndpointNodes(directEndpoints, stack.id)
      const modelChildren: NavigationNode[] = stackModelIds.reduce<NavigationNode[]>((nodes, modelId) => {
        const model = artifacts.models[modelId]
        if (!model) return nodes

        const endpointChildren = buildEndpointNodes(modelEndpointsById.get(modelId) || [], stack.id, modelId)
          .sort(compareNodes)
        const endpointCount = endpointChildren.reduce((count, child) => count + child.endpointCount, 0)

        nodes.push({
          id: `model:${modelId}`,
          type: 'model',
          label: resolveModelLabel(model),
          stackId: stack.id,
          modelId,
          endpointCount,
          modelCount: 0,
          warningCount: endpointChildren.reduce((count, child) => count + child.warningCount, 0),
          errorCount: endpointChildren.reduce((count, child) => count + child.errorCount, 0),
          children: endpointChildren,
        })
        return nodes
      }, [])

      return {
        id: `stack:${stack.id}`,
        type: 'stack',
        label: stack.export_name || stack.id,
        stackId: stack.id,
        endpointCount: stackEndpoints.length,
        modelCount: modelChildren.length,
        warningCount:
          directEndpointChildren.reduce((count, child) => count + child.warningCount, 0)
          + modelChildren.reduce((count, child) => count + child.warningCount, 0),
        errorCount:
          directEndpointChildren.reduce((count, child) => count + child.errorCount, 0)
          + modelChildren.reduce((count, child) => count + child.errorCount, 0),
        children: [...directEndpointChildren, ...modelChildren],
      }
    })
}

export function findNavigationNode(nodes: NavigationNode[], nodeId: string | null): NavigationNode | null {
  if (!nodeId) return null
  for (const node of nodes) {
    if (node.id === nodeId) return node
    const child = findNavigationNode(node.children || [], nodeId)
    if (child) return child
  }
  return null
}
