import { Button, Input, SearchField, Tree, TreeItem, TreeItemContent } from 'react-aria-components'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactElement } from 'react'

import type { DevtoolsViewV5 } from '../devtoolsView'
import { findNavigationNode, type NavigationNode } from '../navigationTree'
import { endpointMethodTone } from './EndpointTransportBadges'

function setsEqual(left: Set<string>, right: Set<string>): boolean {
  if (left.size !== right.size) return false
  for (const value of left) {
    if (!right.has(value)) return false
  }
  return true
}

function filterNode(node: NavigationNode, query: string): NavigationNode | null {
  const matchesSelf = node.label.toLowerCase().includes(query)
  const filteredChildren = (node.children || [])
    .map((child) => filterNode(child, query))
    .filter((child): child is NavigationNode => child !== null)

  if (matchesSelf || filteredChildren.length > 0) {
    return { ...node, children: filteredChildren.length > 0 ? filteredChildren : node.children }
  }

  return null
}

function collectAncestorIds(nodes: NavigationNode[], targetId: string | null): Set<string> {
  const expanded = new Set<string>()

  function walk(node: NavigationNode): boolean {
    const isTarget = node.id === targetId
    if (isTarget) {
      if ((node.children || []).length > 0) expanded.add(node.id)
      return true
    }

    for (const child of node.children || []) {
      if (walk(child)) {
        if ((node.children || []).length > 0) expanded.add(node.id)
        return true
      }
    }

    return false
  }

  for (const node of nodes) walk(node)
  return expanded
}

function collectExpandableIds(nodes: NavigationNode[]): Set<string> {
  const ids = new Set<string>()
  function walk(node: NavigationNode) {
    if ((node.children || []).length > 0) {
      ids.add(node.id)
      for (const child of node.children || []) walk(child)
    }
  }
  for (const node of nodes) walk(node)
  return ids
}

function findNodePath(nodes: NavigationNode[], targetId: string): NavigationNode[] | null {
  for (const node of nodes) {
    if (node.id === targetId) return [node]
    const childPath = node.children ? findNodePath(node.children, targetId) : null
    if (childPath) return [node, ...childPath]
  }
  return null
}

function collectExpandedPathIds(
  nodes: NavigationNode[],
  targetId: string | null,
  includeTarget = true,
): Set<string> {
  if (!targetId) return new Set()
  const path = findNodePath(nodes, targetId)
  if (!path) return new Set()
  const nodesToExpand = includeTarget ? path : path.slice(0, -1)
  return new Set(nodesToExpand.filter((node) => (node.children || []).length > 0).map((node) => node.id))
}

function getNodeMeta(node: NavigationNode): string | null {
  if (node.type === 'stack') return `${node.endpointCount} endpoints · ${node.modelCount} models`
  if (node.type === 'model') return `model · ${node.endpointCount} endpoints`
  if (node.type === 'endpoint_group') return `${node.endpointCount} routes`
  return null
}

function formatStatusCount(count: number): string {
  return count > 99 ? '99+' : String(count)
}

function renderStatusBadges(node: NavigationNode) {
  const badges: ReactElement[] = []

  if (node.warningCount > 0) {
    badges.push(
      <span
        key="warning"
        aria-label={node.type === 'endpoint' ? 'Endpoint warning' : `${node.warningCount} endpoint warnings`}
        className="inline-flex min-w-6 items-center justify-center rounded-pill border border-warning/30 bg-warning-bg px-2 py-1 text-[10px] font-semibold text-warning shadow-sm"
        title={node.type === 'endpoint' ? 'Endpoint warning' : `${node.warningCount} endpoint warnings`}
      >
        {node.type === 'endpoint' ? '!' : formatStatusCount(node.warningCount)}
      </span>,
    )
  }

  if (node.errorCount > 0) {
    badges.push(
      <span
        key="error"
        aria-label={node.type === 'endpoint' ? 'Endpoint error' : `${node.errorCount} endpoint errors`}
        className="inline-flex min-w-6 items-center justify-center rounded-pill border border-danger/30 bg-danger-bg px-2 py-1 text-[10px] font-semibold text-danger shadow-sm"
        title={node.type === 'endpoint' ? 'Endpoint error' : `${node.errorCount} endpoint errors`}
      >
        {node.type === 'endpoint' ? '!' : formatStatusCount(node.errorCount)}
      </span>,
    )
  }

  if (badges.length === 0) return null
  return <div className="flex shrink-0 items-center gap-1.5">{badges}</div>
}

function renderPrimaryLabel(node: NavigationNode) {
  if (node.type === 'endpoint') {
    const [method, ...rest] = node.label.split(' ')
    const path = rest.join(' ')
    return (
      <div className="flex min-w-0 items-center gap-2">
        <span
          data-testid="endpoint-method-badge-tree"
          className={`inline-flex shrink-0 items-center gap-1 rounded-pill px-2 py-0.5 text-[10px] font-semibold uppercase ring-1 ${endpointMethodTone(method)}`}
        >
          {method}
        </span>
        <span className="truncate font-medium text-content">{path}</span>
      </div>
    )
  }

  if (node.type === 'model') {
    return (
      <div className="flex min-w-0 items-center gap-2">
        <span className="inline-flex shrink-0 items-center rounded-pill bg-tertiary/12 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-tertiary ring-1 ring-tertiary/25">
          Model
        </span>
        <span className="truncate font-medium text-content">{node.label}</span>
      </div>
    )
  }

  if (node.type === 'endpoint_group') {
    return (
      <div className="flex min-w-0 items-center gap-2">
        <span className="inline-flex shrink-0 items-center rounded-pill bg-line bg-opacity-60 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-muted ring-1 ring-line">
          Path
        </span>
        <span className="truncate font-medium text-content">{node.label}</span>
      </div>
    )
  }

  return (
    <div className="flex min-w-0 items-center gap-2">
      <span
        data-testid="stack-node-badge"
        className="inline-flex shrink-0 items-center rounded-pill bg-info-bg px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-info ring-1 ring-info/25"
      >
        Stack
      </span>
      <span className="truncate text-sm font-semibold tracking-tight text-content">{node.label}</span>
    </div>
  )
}

function renderTreeItem(node: NavigationNode) {
  const hasChildren = Boolean(node.children && node.children.length > 0)

  return (
    <TreeItem
      id={node.id}
      key={node.id}
      textValue={node.label}
      hasChildItems={hasChildren}
      data-node-id={node.id}
      data-node-type={node.type}
      aria-label={node.label}
    >
      <TreeItemContent>
        {({ isExpanded, isSelected, isFocused, isFocusVisible, level }) => (
          <div
            className={`group flex items-center justify-between gap-3 rounded-2xl border px-3 py-2.5 text-xs transition ${
              isSelected
                ? 'border-primary/50 bg-primary/10 shadow-sm shadow-primary/10'
                : 'border-transparent bg-transparent hover:border-line hover:bg-surface hover:shadow-sm'
            }`}
            style={{ paddingLeft: `${Math.max(level - 1, 0) * 18 + 8}px` }}
            data-focused={isFocused || undefined}
            data-focus-visible={isFocusVisible || undefined}
          >
            <div className="flex min-w-0 items-center gap-2">
              {hasChildren ? (
                <Button
                  slot="chevron"
                  aria-label={`${isExpanded ? 'Collapse' : 'Expand'} ${node.label}`}
                  className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-pill border text-[10px] transition ${
                    isSelected
                      ? 'border-primary/40 bg-surface/80 text-primary'
                      : 'border-line bg-surface/70 text-muted group-hover:border-line-strong group-hover:text-content'
                  }`}
                >
                  {isExpanded ? '▾' : '▸'}
                </Button>
              ) : node.type === 'endpoint' ? null : (
                <span className="inline-block h-4 w-4 shrink-0" aria-hidden="true" />
              )}
              {renderPrimaryLabel(node)}
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              {renderStatusBadges(node)}
              {getNodeMeta(node) ? (
                <span className="shrink-0 rounded-pill border border-line bg-surface px-2.5 py-1 text-[10px] font-medium text-muted shadow-sm">
                  {getNodeMeta(node)}
                </span>
              ) : null}
            </div>
          </div>
        )}
      </TreeItemContent>
      {(node.children || []).map((child) => renderTreeItem(child))}
    </TreeItem>
  )
}

function normalizeSelection(selection: unknown): string | null {
  if (!selection || selection === 'all' || !(Symbol.iterator in Object(selection))) return null
  for (const value of selection as Iterable<unknown>) {
    if (typeof value === 'string') return value
    if (typeof value === 'number') return String(value)
  }
  return null
}

export function NavigationTree(props: {
  artifacts: DevtoolsViewV5
  nodes: NavigationNode[]
  selectedNodeId: string | null
  isSelectionActive?: boolean
  onSelect: (nodeId: string) => void
}) {
  const [query, setQuery] = useState('')
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(() => collectAncestorIds(props.nodes, props.selectedNodeId))
  const treeRootRef = useRef<HTMLDivElement | null>(null)
  const pendingAutoScrollNodeIdRef = useRef<string | null>(null)
  const previousSelectedNodeIdRef = useRef<string | null>(null)
  const selectionFromTreeRef = useRef(false)

  const filteredNodes = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return props.nodes
    return props.nodes
      .map((node) => filterNode(node, q))
      .filter((node): node is NavigationNode => node !== null)
  }, [props.nodes, query])

  useEffect(() => {
    const next = collectAncestorIds(props.nodes, props.selectedNodeId)
    if (query.trim()) {
      for (const nodeId of collectExpandableIds(filteredNodes)) next.add(nodeId)
    }
    setExpandedKeys((current) => (setsEqual(current, next) ? current : next))
  }, [filteredNodes, props.nodes, props.selectedNodeId, query])

  useEffect(() => {
    if (props.selectedNodeId === previousSelectedNodeIdRef.current) return
    const isFirstSelection = previousSelectedNodeIdRef.current === null
    previousSelectedNodeIdRef.current = props.selectedNodeId
    // The automatic first selection of a source keeps the tree at its top; only a later
    // selection made outside the tree, such as a panel shortcut, scrolls to its node.
    if (isFirstSelection || selectionFromTreeRef.current) {
      selectionFromTreeRef.current = false
      pendingAutoScrollNodeIdRef.current = null
      return
    }
    pendingAutoScrollNodeIdRef.current = props.selectedNodeId
  }, [props.selectedNodeId])

  useEffect(() => {
    const pendingNodeId = pendingAutoScrollNodeIdRef.current
    if (!pendingNodeId) return

    const treeRoot = treeRootRef.current
    if (!treeRoot) return

    const selectedNode = Array.from(treeRoot.querySelectorAll<HTMLElement>('[data-node-id]')).find(
      (element) => element.dataset.nodeId === pendingNodeId,
    )
    if (!selectedNode) return

    selectedNode.scrollIntoView({ block: 'start', inline: 'nearest' })
    pendingAutoScrollNodeIdRef.current = null
  }, [expandedKeys, filteredNodes, props.selectedNodeId])

  return (
    <div ref={treeRootRef} className="flex flex-col gap-3">
      <div className="flex items-center justify-between px-1">
        <div className="panel-heading">Stacks</div>
        <div className="text-[11px] text-muted">{filteredNodes.length} visible</div>
      </div>

      <div className="table-shell flex flex-col rounded-3xl border border-line bg-surface/75 shadow-inner dark:bg-canvas/60">
        <div className="shrink-0 border-b border-line bg-surface/85 p-3">
          <SearchField aria-label="Search navigation tree">
            <div className="relative">
              <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-xs text-subtle">Search</span>
              <Input
                className="surface-input pl-20 text-sm"
                value={query}
                onChange={(event) => setQuery(event.currentTarget.value)}
                placeholder="stacks, models, endpoints"
              />
            </div>
          </SearchField>
        </div>

        <Tree
          aria-label="Stack-first navigation"
          className="space-y-1 p-2"
          selectionMode="single"
          selectedKeys={props.isSelectionActive !== false && props.selectedNodeId ? [props.selectedNodeId] : []}
          expandedKeys={expandedKeys}
          onExpandedChange={(keys) => {
            const next = new Set(Array.from(keys as Iterable<string>))
            if (query.trim()) {
              setExpandedKeys(next)
              return
            }

            const added = Array.from(next).filter((nodeId) => !expandedKeys.has(nodeId))
            if (added.length > 0) {
              const expandedNodeId = added[added.length - 1]
              setExpandedKeys(collectExpandedPathIds(props.nodes, expandedNodeId))
              return
            }

            if (next.size === 0) {
              setExpandedKeys(next)
              return
            }

            let deepestNodeId: string | null = null
            let deepestLevel = -1
            for (const nodeId of next) {
              const level = findNodePath(props.nodes, nodeId)?.length ?? -1
              if (level > deepestLevel) {
                deepestLevel = level
                deepestNodeId = nodeId
              }
            }
            setExpandedKeys(collectExpandedPathIds(props.nodes, deepestNodeId))
          }}
          onSelectionChange={(selection) => {
            const nodeId = normalizeSelection(selection)
            if (!nodeId) return
            const selectedNode = findNavigationNode(props.nodes, nodeId)
            if (selectedNode?.type === 'endpoint_group') {
              setExpandedKeys((current) => {
                if (query.trim()) {
                  const next = new Set(current)
                  if (next.has(nodeId)) next.delete(nodeId)
                  else next.add(nodeId)
                  return next
                }
                return current.has(nodeId)
                  ? collectExpandedPathIds(props.nodes, nodeId, false)
                  : collectExpandedPathIds(props.nodes, nodeId)
              })
              return
            }
            selectionFromTreeRef.current = true
            props.onSelect(nodeId)
          }}
        >
          {filteredNodes.map((node) => renderTreeItem(node))}
        </Tree>
      </div>
    </div>
  )
}
