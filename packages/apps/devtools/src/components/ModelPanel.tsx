import { Cell, Column, Row, Table, TableBody, TableHeader } from 'react-aria-components'

import type { DevtoolsEndpoint, DevtoolsModelField, DevtoolsViewV5 } from '../devtoolsView'
import { ArtifactHero } from './ArtifactHero'
import { EndpointTransportBadges } from './EndpointTransportBadges'
import { HighlightedCodeBlock } from './HighlightedCodeBlock'
import { MetadataGroupSection } from './MetadataGroupSection'

function formatValue(value: unknown): string {
  if (value == null) return 'None'
  if (typeof value === 'string') return value
  return JSON.stringify(value)
}

function formatConstraints(field: DevtoolsModelField): string {
  const entries = Object.entries(field.constraints || {})
  if (entries.length === 0) return '—'
  return entries.map(([key, value]) => `${key}: ${formatValue(value)}`).join(', ')
}

export function ModelPanel(props: { artifacts: DevtoolsViewV5; modelId: string }) {
  const model = props.artifacts.models[props.modelId]
  if (!model) {
    return <div className="panel-card text-sm text-muted">Model not found.</div>
  }

  const hasEnums = Object.keys(model.enums).length > 0
  const hasNamespaces = Object.keys(model.namespaces).length > 0
  const routeEntries = Object.entries(model.routes)
  const hasDeclaredRoutes = routeEntries.length > 0
  const schemaBindings = model.schemas || { input: {}, output: {} }
  const relatedEndpoints = model.endpoint_ids
    .map((endpointId) => props.artifacts.endpoints[endpointId])
    .filter((endpoint): endpoint is DevtoolsEndpoint => Boolean(endpoint))
  const pluginAttachment = model.plugin_name ? [model.plugin_name] : []

  return (
    <div className="space-y-6">
      <ArtifactHero
        sectionLabel="Identity"
        recordType={model.kind || 'model'}
        title={model.name}
        summary={model.summary}
        description={model.description}
        stats={[
          { label: 'Record id', value: model.id, mono: true },
          { label: 'Module', value: model.module || 'None' },
          { label: 'Table', value: model.table_name },
        ]}
        className="panel-card overflow-hidden bg-gradient-to-br from-surface via-surface-muted to-canvas border border-primary/25 shadow-panel text-content"
        sectionLabelClassName="panel-heading text-primary/80"
        recordTypeClassName="mt-3 text-xs font-medium uppercase tracking-[0.18em] text-primary/70"
        summaryClassName="mt-4 text-base text-content"
        descriptionClassName="mt-3 max-w-3xl whitespace-pre-wrap text-sm leading-6 text-muted"
        statLabelClassName="panel-heading text-primary/70"
      />

      {hasDeclaredRoutes ? (
        <section className="section-card">
          <div className="flex items-center justify-between gap-3">
            <div>
              <div className="panel-heading">Surface</div>
              <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">
                Declared route surface
              </h3>
            </div>
            <span className="stat-chip">{routeEntries.length} routes</span>
          </div>
          <div className="table-shell">
            <Table aria-label="Model route metadata" className="detail-table">
              <TableHeader>
                <Column isRowHeader className="detail-column">Route</Column>
                <Column className="detail-column">HTTP</Column>
                <Column className="detail-column">Path</Column>
                <Column className="detail-column">Status</Column>
              </TableHeader>
              <TableBody>
                {routeEntries.map(([routeName, route]) => {
                  return (
                    <Row key={routeName} className="bg-surface/70 transition dark:bg-transparent">
                      <Cell className="detail-cell min-w-0">
                        <div className="font-medium text-content">{routeName}</div>
                        <div className="font-mono text-[11px] text-muted">
                          {route.operation_id || 'No operation id'}
                        </div>
                      </Cell>
                      <Cell className="detail-cell">
                        <EndpointTransportBadges
                          method={route.http_method}
                          stream={route.stream}
                          size="compact"
                          tone="surface"
                        />
                      </Cell>
                      <Cell className="detail-cell min-w-0">
                        <div className="font-mono text-[11px]">{route.path}</div>
                        {route.summary ? (
                          <div className="mt-1 text-xs text-muted">{route.summary}</div>
                        ) : null}
                      </Cell>
                      <Cell className="detail-cell">Authored</Cell>
                    </Row>
                  )
                })}
              </TableBody>
            </Table>
          </div>
        </section>
      ) : null}

      <section className="section-card">
        <div className="flex items-center justify-between gap-3">
          <div>
            <div className="panel-heading">Surface</div>
            <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">
              Related endpoints
            </h3>
          </div>
          <span className="stat-chip">{relatedEndpoints.length} endpoints</span>
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          {relatedEndpoints.length > 0 ? (
            relatedEndpoints.map((endpoint) => (
              <span key={endpoint.id} className="soft-pill font-mono text-[11px]">
                {hasDeclaredRoutes ? `${endpoint.method} ${endpoint.path}` : endpoint.id}
              </span>
            ))
          ) : (
            <span className="soft-pill">None</span>
          )}
        </div>
      </section>

      <section className="grid gap-4 xl:grid-cols-[minmax(0,1.4fr)_minmax(20rem,0.95fr)]">
        <div className="space-y-4">
          <section className="section-card">
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className="panel-heading">Contract</div>
                <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">Fields</h3>
              </div>
              <span className="stat-chip">{model.fields.length} fields</span>
            </div>
            <div className="table-shell">
              <Table aria-label="Model fields" className="detail-table">
                <TableHeader>
                  <Column isRowHeader className="detail-column">Field</Column>
                  <Column className="detail-column">Type</Column>
                  <Column className="detail-column">Required</Column>
                  <Column className="detail-column">Default</Column>
                  <Column className="detail-column">Constraints</Column>
                </TableHeader>
                <TableBody>
                  {model.fields.map((field) => (
                    <Row key={field.name} className="bg-surface/70 transition dark:bg-transparent">
                      <Cell className="detail-cell font-medium text-content">{field.name}</Cell>
                      <Cell className="detail-cell">
                        <span className="rounded-pill border border-tertiary/30 bg-tertiary/12 px-2.5 py-1 text-[11px] font-medium text-tertiary">
                          {field.type}
                        </span>
                      </Cell>
                      <Cell className="detail-cell">{field.required ? 'Required' : 'Optional'}</Cell>
                      <Cell className="detail-cell font-mono text-xs">{formatValue(field.default)}</Cell>
                      <Cell className="detail-cell text-xs leading-6">{formatConstraints(field)}</Cell>
                    </Row>
                  ))}
                </TableBody>
              </Table>
            </div>
          </section>

          <section className="section-card">
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className="panel-heading">Contract</div>
                <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">Indexes</h3>
              </div>
              <span className="stat-chip">{model.indexes.length} indexes</span>
            </div>
            {model.indexes.length > 0 ? (
              <div className="table-shell">
                <Table aria-label="Model indexes" className="detail-table">
                  <TableHeader>
                    <Column isRowHeader className="detail-column">Index</Column>
                    <Column className="detail-column">Fields</Column>
                    <Column className="detail-column">Uniqueness</Column>
                  </TableHeader>
                  <TableBody>
                    {model.indexes.map((index) => (
                      <Row key={index.name || index.fields.join(',')} className="bg-surface/70 transition dark:bg-transparent">
                        <Cell className="detail-cell font-medium text-content">{index.name || 'unnamed'}</Cell>
                        <Cell className="detail-cell">{index.fields.join(', ')}</Cell>
                        <Cell className="detail-cell">{index.unique ? 'Unique' : 'Non-unique'}</Cell>
                      </Row>
                    ))}
                  </TableBody>
                </Table>
              </div>
            ) : (
              <div className="panel-card-muted text-sm text-muted">No indexes declared.</div>
            )}
          </section>
        </div>

        <div className="space-y-4">
          <section className="section-card">
            <div>
              <div className="panel-heading">Contract</div>
              <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">Enums</h3>
            </div>
            {hasEnums ? (
              <HighlightedCodeBlock code={JSON.stringify(model.enums, null, 2)} language="json" />
            ) : (
              <div className="panel-card-muted text-sm text-muted">No enums declared.</div>
            )}
          </section>

          <section className="section-card">
            <div>
              <div className="panel-heading">Contract</div>
              <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">Namespaces</h3>
            </div>
            {hasNamespaces ? (
              <HighlightedCodeBlock code={JSON.stringify(model.namespaces, null, 2)} language="json" />
            ) : (
              <div className="panel-card-muted text-sm text-muted">No namespaces declared.</div>
            )}
          </section>

          <section className="section-card">
            <div>
              <div className="panel-heading">Contract</div>
              <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">Schema bindings</h3>
            </div>
            <HighlightedCodeBlock code={JSON.stringify(schemaBindings, null, 2)} language="json" />
          </section>
        </div>
      </section>

      <MetadataGroupSection
        sectionLabel="Diagnostics"
        title="Raw linkage ids"
        collapsible
        groups={[
          { label: 'Compiled endpoint ids', values: model.endpoint_ids },
        ]}
      />

      <MetadataGroupSection
        sectionLabel="Composition"
        title="Artifact composition"
        collapsible
        groups={[
          { label: 'Owning stack ids', values: model.stack_ids },
          { label: 'Plugin attachment', values: pluginAttachment, emptyLabel: 'None' },
        ]}
      />
    </div>
  )
}
