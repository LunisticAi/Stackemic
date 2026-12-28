import { HighlightedCodeBlock } from './HighlightedCodeBlock'

type SchemaViewProps = {
  title: string
  schema: unknown
  emptyText?: string
}

function hasRef(value: unknown): boolean {
  if (!value || typeof value !== 'object') return false
  if (typeof (value as { $ref?: unknown }).$ref === 'string') return true
  for (const child of Object.values(value as Record<string, unknown>)) {
    if (hasRef(child)) return true
  }
  return false
}

export function SchemaView(props: SchemaViewProps) {
  const hasReference = hasRef(props.schema)
  const text = props.schema == null ? null : JSON.stringify(props.schema, null, 2)

  return (
    <section className="section-card">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="panel-heading">Resolved schema</div>
          <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">{props.title}</h3>
        </div>
        <span className={`rounded-pill px-3 py-1 text-[11px] font-medium ring-1 ${
          hasReference
            ? 'bg-danger-bg text-danger ring-danger/25'
            : text
              ? 'bg-success-bg text-success ring-success/25'
              : 'bg-line text-muted ring-line'
        }`}>
          {hasReference ? 'Invalid' : text ? 'Resolved' : 'Empty'}
        </span>
      </div>

      {hasReference ? (
        <div className="rounded-2xl border border-danger/30 bg-danger-bg px-4 py-3 text-sm text-danger">
          Unresolved schema reference detected. Fix artifact compiler output.
        </div>
      ) : text ? (
        <HighlightedCodeBlock code={text} language="json" className="max-h-80" />
      ) : (
        <div className="panel-card-muted text-sm text-muted">{props.emptyText ?? 'None'}</div>
      )}
    </section>
  )
}
