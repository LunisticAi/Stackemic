import type { DevtoolsViewV5 } from '../devtoolsView'

function pillTone(isPrimary: boolean): string {
  return isPrimary
    ? 'border-info/30 bg-info-bg text-info'
    : 'border-line bg-surface/80 text-muted dark:bg-canvas/50'
}

export function AdapterTopologySection(props: {
  artifacts: DevtoolsViewV5
  onOpenAdapters?: (outputName: string) => void
}) {
  const adapters = Object.values(props.artifacts.adapters).sort((left, right) =>
    left.output_name.localeCompare(right.output_name),
  )

  return (
    <section className="section-card">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="panel-heading">Topology</div>
          <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">Adapter outputs</h3>
        </div>
        <span className="stat-chip">{adapters.length} outputs</span>
      </div>
      <ul className="mt-4 grid gap-3 md:grid-cols-2">
        {adapters.map((adapter) => (
          <li key={adapter.output_name} className="rounded-2xl border border-line bg-surface/80 px-4 py-3 shadow-sm dark:bg-canvas/50">
            <div className="flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="text-xs font-medium uppercase tracking-[0.18em] text-muted">{adapter.output_name}</div>
                <div className="mt-1 truncate text-sm font-medium text-content">{adapter.adapter_name}</div>
              </div>
              <div className="flex flex-wrap justify-end gap-2">
                {adapter.metadata.internal === true ? <span className="soft-pill">Internal</span> : null}
                <span className={`soft-pill ${pillTone(adapter.is_primary)}`}>{adapter.is_primary ? 'Primary' : adapter.kind || 'adapter'}</span>
              </div>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <span className="soft-pill">{adapter.visible_route_count}/{adapter.route_count} visible</span>
              {adapter.transports.map((transport) => <span key={transport} className="soft-pill font-mono text-[11px]">{transport}</span>)}
            </div>
            <button
              type="button"
              className="mt-3 text-sm font-medium text-primary underline-offset-4 hover:underline"
              onClick={() => {
                props.onOpenAdapters?.(adapter.output_name)
              }}
            >View adapter documentation</button>
          </li>
        ))}
      </ul>
    </section>
  )
}
