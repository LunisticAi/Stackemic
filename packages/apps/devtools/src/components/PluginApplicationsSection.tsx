import type { DevtoolsViewV5 } from '../devtoolsView'

function formatScopeLabel(scope: { kind: string; name: string; stack_name: string | null }): string {
  if (scope.kind === 'stack' && scope.stack_name) {
    return `${scope.name} · ${scope.stack_name}`
  }
  return scope.name
}

export function PluginApplicationsSection(props: {
  artifacts: DevtoolsViewV5
  title: string
  pluginApplicationIds?: string[]
  scope?: 'app' | 'stack' | 'all'
}) {
  const pluginApplications = props.pluginApplicationIds
    ? props.pluginApplicationIds
        .map((id) => props.artifacts.plugins[id])
        .filter((item): item is NonNullable<typeof item> => Boolean(item))
    : Object.values(props.artifacts.plugins)
        .filter((plugin) => props.scope === 'all' || !props.scope || plugin.scope.kind === props.scope)
        .sort((left, right) =>
          left.scope.kind.localeCompare(right.scope.kind)
          || left.scope.name.localeCompare(right.scope.name)
          || left.id.localeCompare(right.id),
        )

  return (
    <section className="section-card">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="panel-heading">Composition</div>
          <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">{props.title}</h3>
        </div>
        <span className="stat-chip">{pluginApplications.length} applications</span>
      </div>
      <div className="mt-4 grid gap-3 md:grid-cols-2">
        {pluginApplications.length > 0 ? (
          pluginApplications.map((plugin) => (
            <div
              key={plugin.id}
              className="rounded-2xl border border-line bg-surface/80 px-4 py-3 shadow-sm dark:bg-canvas/50"
            >
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-xs font-medium uppercase tracking-[0.18em] text-muted">
                    {plugin.name}
                  </div>
                  <div className="mt-1 truncate text-sm font-medium text-content">
                    {plugin.class_name}
                  </div>
                </div>
                <span className="soft-pill">{plugin.source}</span>
              </div>
              <div className="mt-2 flex flex-wrap gap-2 text-sm text-muted">
                <span>{formatScopeLabel(plugin.scope)}</span>
                <span className="soft-pill">{plugin.scope.kind}</span>
              </div>
              <div className="mt-3 flex flex-wrap gap-2">
                {plugin.contribution_kinds.length > 0 ? (
                  plugin.contribution_kinds.map((kind) => (
                    <span key={kind} className="soft-pill font-mono text-[11px]">
                      {kind}
                    </span>
                  ))
                ) : (
                  <span className="soft-pill">No contributions</span>
                )}
              </div>
              <div className="mt-3 text-xs text-muted">
                <div>Options: {Object.keys(plugin.options || {}).length}</div>
                {(plugin.requirements || []).length > 0 ? (
                  <div className="mt-1">
                    Requirements:
                    {(plugin.requirements || []).map((req) => (
                      <span key={`${req.kind}:${req.name}`} className="ml-2 soft-pill font-mono text-[11px]">
                        {req.kind}:{req.name}
                      </span>
                    ))}
                  </div>
                ) : null}
              </div>
            </div>
          ))
        ) : (
          <div className="rounded-2xl border border-line bg-surface/80 px-4 py-3 text-sm text-muted shadow-sm dark:bg-canvas/50 md:col-span-2">
            None
          </div>
        )}
      </div>
    </section>
  )
}
