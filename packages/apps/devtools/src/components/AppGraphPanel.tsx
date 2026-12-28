import { useMemo } from 'react'

export function AppGraphPanel({ graph }: { graph?: Record<string, unknown> }) {
  const json = useMemo(() => graph ? JSON.stringify(graph, null, 2) : null, [graph])

  if (json === null) {
    return (
      <div className="panel-card text-sm text-muted">
        <h2 className="panel-title">App configuration graph unavailable</h2>
        <p className="mt-3 panel-subtitle">
          Select a live runtime that publishes its configuration graph. Demo sources do not include an app configuration graph.
        </p>
      </div>
    )
  }

  return (
    <section className="min-w-0 space-y-4">
      <div>
        <h2 className="panel-title">App configuration graph</h2>
        <p className="mt-2 panel-subtitle">Complete configuration from the selected runtime.</p>
      </div>
      <pre aria-label="Full app graph JSON" tabIndex={0} className="code-block focus:outline-none focus:ring-2 focus:ring-focus">
        <code>{json}</code>
      </pre>
    </section>
  )
}
