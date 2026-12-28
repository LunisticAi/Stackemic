import type { AdapterRequirement } from '../adapterDocumentation'

export function AdapterRequirements(props: {
  requirements: AdapterRequirement[]
  emptyText?: string
}) {
  if (props.requirements.length === 0) {
    return <p className="text-sm text-muted">{props.emptyText ?? 'No additional requirements.'}</p>
  }

  return (
    <ul className="grid gap-3">
      {props.requirements.map((requirement) => (
        <li key={requirement.id} className="rounded-xl border border-line bg-surface-muted px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="font-medium text-content">{requirement.title}</h4>
            <span className="soft-pill">{requirement.status}</span>
            <span className="soft-pill">{requirement.required ? 'Required' : 'Optional'}</span>
            <span className="soft-pill">{requirement.kind}</span>
          </div>
          <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-muted">{requirement.description}</p>
          {requirement.evidence ? <p className="mt-2 text-sm text-content">Evidence: {requirement.evidence}</p> : null}
          {requirement.remediation ? <p className="mt-2 text-sm text-content">Next step: {requirement.remediation}</p> : null}
          {requirement.plugin_ids.length ? (
            <p className="mt-2 text-xs text-muted">Plugins: {requirement.plugin_ids.join(', ')}</p>
          ) : null}
        </li>
      ))}
    </ul>
  )
}
