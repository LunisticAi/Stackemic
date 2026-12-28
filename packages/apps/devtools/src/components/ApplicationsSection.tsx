import type { DevtoolsApplication } from '../devtoolsView'

export function ApplicationsSection(props: {
  applications: Record<string, DevtoolsApplication>
}) {
  const applications = Object.values(props.applications).sort((left, right) =>
    left.name.localeCompare(right.name),
  )
  if (!applications.length) return null

  return (
    <section data-testid="applications-section" className="panel-card shrink-0">
      <div className="flex items-center justify-between gap-3">
        <div className="panel-heading">Applications</div>
        <span className="stat-chip">{applications.length} composed</span>
      </div>
      <div className="mt-3 space-y-2">
        {applications.map((application) => (
          <div
            key={application.name}
            className="rounded-2xl border border-line bg-surface-muted px-3 py-2.5"
          >
            <div className="flex items-center justify-between gap-3">
              <span className="truncate text-sm font-semibold text-content">{application.name}</span>
              <span className="soft-pill">{application.mode}</span>
            </div>
            <dl className="mt-2 grid gap-1 text-xs text-muted">
              <div className="flex items-center justify-between gap-3">
                <dt>Project</dt>
                <dd className="truncate font-mono text-content">{application.project_key}</dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt>Status</dt>
                <dd className="text-content">{application.runtime_status}</dd>
              </div>
              {application.mount_path ? (
                <div className="flex items-center justify-between gap-3">
                  <dt>Mount</dt>
                  <dd className="truncate font-mono text-content">{application.mount_path}</dd>
                </div>
              ) : null}
            </dl>
          </div>
        ))}
      </div>
    </section>
  )
}
