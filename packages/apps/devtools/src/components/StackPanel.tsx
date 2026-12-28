import type { DevtoolsEndpoint, DevtoolsViewV5 } from '../devtoolsView'
import type { NavigationNode } from '../navigationTree'
import { AdapterTopologySection } from './AdapterTopologySection'
import { ArtifactHero } from './ArtifactHero'
import { EndpointTransportBadges } from './EndpointTransportBadges'
import { MetadataGroupSection } from './MetadataGroupSection'
import { PluginApplicationsSection } from './PluginApplicationsSection'

type StackPathSummary = {
  id: string
  path: string
  summary: string
  firstEndpointId: string
  routes: DevtoolsEndpoint[]
  endpointCount: number
  warningCount: number
  errorCount: number
}

function collectPathEndpoints(
  node: NavigationNode,
  artifacts: DevtoolsViewV5,
): DevtoolsEndpoint[] {
  if (node.type === 'endpoint') {
    const endpoint = node.endpointId ? artifacts.endpoints[node.endpointId] : null
    return endpoint ? [endpoint] : []
  }
  return (node.children || []).flatMap((child) => collectPathEndpoints(child, artifacts))
}

function normalizeEndpointPath(path: string): string {
  const trimmed = path.trim()
  if (!trimmed || trimmed === '/') return '/'
  return trimmed.length > 1 ? trimmed.replace(/\/+$/, '') : trimmed
}

function collectExactPathEndpoints(
  node: NavigationNode,
  artifacts: DevtoolsViewV5,
): DevtoolsEndpoint[] {
  if (node.type !== 'endpoint_group') return []
  const groupPath = normalizeEndpointPath(node.groupPath || node.label)
  const exactEndpoints = (node.children || [])
    .filter((child) => child.type === 'endpoint' && normalizeEndpointPath(child.path || '') === groupPath)
    .map((child) => (child.endpointId ? artifacts.endpoints[child.endpointId] : null))
    .filter((endpoint): endpoint is DevtoolsEndpoint => Boolean(endpoint))
  return exactEndpoints
}

function buildStackPathSummaries(
  stackNode: NavigationNode,
  artifacts: DevtoolsViewV5,
): StackPathSummary[] {
  const summaries: StackPathSummary[] = []

  const visit = (node: NavigationNode) => {
    if (node.type === 'model') {
      for (const child of node.children || []) visit(child)
      return
    }
    if (node.type !== 'endpoint_group' && node.type !== 'endpoint') return

    const endpoints = node.type === 'endpoint_group'
      ? collectExactPathEndpoints(node, artifacts)
      : collectPathEndpoints(node, artifacts)
    if (endpoints.length === 0) return

    const firstEndpoint = endpoints[0]
    const summary =
      firstEndpoint.summary
      || firstEndpoint.description
      || `${endpoints.length} route${endpoints.length === 1 ? '' : 's'} at this path.`

    summaries.push({
      id: node.id,
      path: node.type === 'endpoint_group' ? node.label : firstEndpoint.path,
      summary,
      firstEndpointId: firstEndpoint.id,
      routes: endpoints.slice().sort((left, right) =>
        left.path.localeCompare(right.path)
        || left.method.localeCompare(right.method)
        || left.id.localeCompare(right.id),
      ),
      endpointCount: endpoints.length,
      warningCount: node.warningCount,
      errorCount: node.errorCount,
    })
  }

  for (const child of stackNode.children || []) visit(child)

  return summaries.sort((left, right) => left.path.localeCompare(right.path) || left.id.localeCompare(right.id))
}

export function StackPanel(props: {
  artifacts: DevtoolsViewV5
  stackId: string
  stackNode: NavigationNode
  onOpenEndpoint: (endpointId: string) => void
  onOpenAdapters?: (outputName: string) => void
}) {
  const stack = props.artifacts.stacks[props.stackId]
  if (!stack) {
    return <div className="panel-card text-sm text-muted">Stack not found.</div>
  }

  const pluginApplicationIds = Array.isArray(stack.plugin_application_ids) ? stack.plugin_application_ids : []
  const surfaceIds = Array.isArray(stack.surface_ids) ? stack.surface_ids : []
  const pathSummaries = buildStackPathSummaries(props.stackNode, props.artifacts)

  return (
    <div className="space-y-6">
      <ArtifactHero
        sectionLabel="Identity"
        recordType={stack.kind || 'stack'}
        title={stack.export_name}
        summary={stack.summary}
        description={stack.description}
        stats={[
          { label: 'Stack id', value: stack.id, mono: true },
          { label: 'Module', value: stack.module || 'None' },
          { label: 'Method count', value: stack.method_count },
        ]}
        className="panel-card overflow-hidden bg-gradient-to-br from-surface via-surface-muted to-canvas border border-primary/25 text-content shadow-panel"
        sectionLabelClassName="panel-heading text-primary/80"
        recordTypeClassName="mt-3 text-xs font-medium uppercase tracking-[0.18em] text-primary/70"
        summaryClassName="mt-4 text-base text-content"
        descriptionClassName="mt-3 max-w-3xl whitespace-pre-wrap text-sm leading-6 text-muted"
        statLabelClassName="panel-heading text-primary/70"
      />

      <section className="section-card">
        <div className="mb-4">
          <div className="panel-heading">Identity</div>
          <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">
            Primary model
          </h3>
        </div>
        <div
          data-legacy-label="Primary model id"
          className="rounded-2xl border border-line bg-surface/80 px-4 py-3 shadow-sm dark:bg-canvas/50"
        >
          <div className="text-xs font-medium uppercase tracking-[0.18em] text-muted">Model id</div>
          <div className="mt-2 flex flex-wrap gap-2">
            <span className="soft-pill font-mono text-[11px]">
              {stack.primary_model_id ? stack.primary_model_id.split(':').pop() || stack.primary_model_id : 'None'}
            </span>
          </div>
        </div>
      </section>

      <AdapterTopologySection artifacts={props.artifacts} onOpenAdapters={props.onOpenAdapters} />

      <section className="section-card">
        <div className="flex items-center justify-between gap-3">
          <div>
            <div className="panel-heading">Surface</div>
            <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">
              Exact path inventory
            </h3>
          </div>
          <span className="stat-chip">{pathSummaries.length} paths</span>
        </div>

        <div className="table-shell">
          <div className="grid grid-cols-[minmax(0,1.45fr)_minmax(14rem,0.95fr)_auto]">
            <div className="detail-column">Path</div>
            <div className="detail-column">Routes</div>
            <div className="detail-column text-right">Open</div>
          </div>
          <div className="divide-y divide-line">
            {pathSummaries.map((pathSummary) => (
              <button
                key={pathSummary.id}
                type="button"
                data-testid={`stack-path-shortcut:${pathSummary.path}`}
                data-endpoint-ids={pathSummary.routes.map((endpoint) => endpoint.id).join(' | ')}
                onClick={() => props.onOpenEndpoint(pathSummary.firstEndpointId)}
                className="grid w-full grid-cols-[minmax(0,1.45fr)_minmax(14rem,0.95fr)_auto] text-left transition hover:bg-info-bg"
              >
                <div className="detail-cell min-w-0 space-y-1">
                  <div className="truncate font-medium text-content">
                    {pathSummary.path}
                  </div>
                  <div className="text-sm leading-6 text-muted">
                    {pathSummary.summary}
                  </div>
                </div>
                <div className="detail-cell">
                  <div className="space-y-2">
                    {pathSummary.routes.map((endpoint) => (
                      <div key={endpoint.id} className="flex min-w-0 items-center gap-2">
                        <EndpointTransportBadges
                          method={endpoint.method}
                          adapterExposure={endpoint.adapter_exposure}
                        />
                        <span className="truncate text-xs text-muted">
                          {endpoint.path}
                        </span>
                      </div>
                    ))}
                    <div className="flex flex-wrap gap-2">
                      <span className="soft-pill">
                        {pathSummary.endpointCount} route{pathSummary.endpointCount === 1 ? '' : 's'}
                      </span>
                      {pathSummary.errorCount > 0 ? (
                        <span className="soft-pill border-danger/30 bg-danger-bg text-danger">
                          {pathSummary.errorCount} error{pathSummary.errorCount === 1 ? '' : 's'}
                        </span>
                      ) : null}
                      {pathSummary.warningCount > 0 ? (
                        <span className="soft-pill border-warning/30 bg-warning-bg text-warning">
                          {pathSummary.warningCount} warning{pathSummary.warningCount === 1 ? '' : 's'}
                        </span>
                      ) : null}
                    </div>
                  </div>
                </div>
                <div className="detail-cell flex items-center justify-end">
                  <span className="soft-pill">Open path</span>
                </div>
              </button>
            ))}
          </div>
        </div>
      </section>

      <PluginApplicationsSection
        artifacts={props.artifacts}
        title="Application-scoped plugin applications"
        scope="app"
      />

      <PluginApplicationsSection
        artifacts={props.artifacts}
        title="Stack-scoped plugin applications"
        pluginApplicationIds={pluginApplicationIds}
      />

      <MetadataGroupSection
        sectionLabel="Diagnostics"
        title="Raw linkage ids"
        collapsible
        groups={[
          { label: 'Compiled endpoint ids', values: stack.endpoint_ids },
        ]}
      />

      <MetadataGroupSection
        sectionLabel="Composition"
        title="Artifact composition"
        collapsible
        groups={[
          { label: 'Model ids', values: stack.model_ids },
          { label: 'Plugin application ids', values: pluginApplicationIds },
          { label: 'Surface ids', values: surfaceIds },
        ]}
      />
    </div>
  )
}
