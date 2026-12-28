import type { AdapterEntity } from '../adapterDocumentation'
import { HighlightedCodeBlock } from './HighlightedCodeBlock'

export function AdapterSchemaView(props: {
  title: string
  schema: AdapterEntity['input_schema']
  source: AdapterEntity['schema_source']
  emptyText: string
}) {
  return (
    <section className="section-card">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="panel-heading">Native schema</div>
          <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">{props.title}</h3>
        </div>
        <span className="soft-pill">Source: {props.source}</span>
      </div>
      {props.schema === null ? (
        <p className="panel-card-muted text-sm text-muted">{props.emptyText}</p>
      ) : (
        <HighlightedCodeBlock code={JSON.stringify(props.schema, null, 2)} language="json" className="max-h-[28rem]" />
      )}
    </section>
  )
}
