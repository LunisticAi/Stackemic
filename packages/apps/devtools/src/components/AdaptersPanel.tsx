import { useMemo } from 'react'
import { Tab, TabList, TabPanel, Tabs } from 'react-aria-components'

import type { AdapterDocument } from '../adapterDocumentation'
import { AdapterEntityPanel } from './AdapterEntityPanel'
import { AdapterRequirements } from './AdapterRequirements'
import { HighlightedCodeBlock } from './HighlightedCodeBlock'

function validatedRuntimeOrigin(value?: string | null): string | null {
  if (!value) return null
  try {
    const parsed = new URL(value)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.origin : null
  } catch {
    return null
  }
}

function safeHttpLink(value: string | null, runtimeOrigin?: string | null): string | null {
  if (!value) return null
  try {
    const origin = validatedRuntimeOrigin(runtimeOrigin)
    const resolvedValue = value.includes('{base_url}')
      ? origin ? value.split('{base_url}').join(origin) : null
      : value
    if (!resolvedValue || /\{[^{}]*\}/.test(resolvedValue)) return null
    const resolved = new URL(resolvedValue, origin || undefined)
    return resolved.protocol === 'http:' || resolved.protocol === 'https:' ? resolved.toString() : null
  } catch {
    return null
  }
}

export type AdaptersPanelProps = {
  documents: Record<string, AdapterDocument>
  selectedOutputName: string | null
  selectedEntityId: string | null
  runtimeOrigin?: string | null
  onSelectOutput: (outputName: string) => void
  onSelectEntity: (entityId: string) => void
}

export function AdaptersPanel(props: AdaptersPanelProps) {
  const outputNames = useMemo(() => Object.keys(props.documents).sort((left, right) => left.localeCompare(right)), [props.documents])
  const outputName = outputNames.includes(props.selectedOutputName || '')
    ? props.selectedOutputName!
    : outputNames[0]
  const document = outputName ? props.documents[outputName] : null
  const selectedEntity = document?.entities.find((entity) => entity.id === props.selectedEntityId)
    || document?.entities[0]
  const selectedSurfaceName = selectedEntity
    ? document?.surfaces.find((surface) => surface.id === selectedEntity.surface_id)?.name || selectedEntity.surface_id
    : null

  if (!document) {
    return <div className="panel-card text-sm text-muted">No configured adapter outputs.</div>
  }

  return (
    <div className="grid min-w-0 gap-5 xl:grid-cols-[minmax(14rem,0.7fr)_minmax(0,2fr)]">
      <nav aria-label="Adapter outputs" className="section-card h-fit">
        <div className="panel-heading">Configured outputs</div>
        <ul className="mt-3 grid gap-2">
          {outputNames.map((name) => {
            const item = props.documents[name]
            return (
              <li key={name}>
                <button
                  type="button"
                  aria-current={name === outputName ? 'true' : undefined}
                  onClick={() => props.onSelectOutput(name)}
                  className={`w-full rounded-xl border px-3 py-2 text-left ${name === outputName ? 'border-primary/40 bg-primary/10' : 'border-line bg-surface-muted hover:border-primary/30'}`}
                >
                  <span className="block font-medium text-content">{item.title}</span>
                  <span className="mt-1 block text-xs text-muted">{name} · {item.entities.length} entities</span>
                </button>
              </li>
            )
          })}
        </ul>
      </nav>

      <section className="section-card min-w-0">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="panel-heading">{document.adapter_name} · {document.output_name}</div>
            <h2 className="mt-1 text-2xl font-semibold tracking-tight text-content">{document.title}</h2>
            <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-muted">{document.description || 'No description provided.'}</p>
          </div>
          <span className="soft-pill">{document.status}</span>
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          <span className="stat-chip">{document.entities.length} entities</span>
          <span className="stat-chip">{document.surfaces.length} surfaces</span>
          <span className="soft-pill">Catalog: {document.catalog_scope}</span>
        </div>

        <Tabs key={document.output_name} defaultSelectedKey="overview" className="mt-5">
          <TabList aria-label={`${document.title} views`} className="flex gap-2 border-b border-line">
            {(['overview', 'json'] as const).map((id) => (
              <Tab key={id} id={id} className={({ isSelected, isFocusVisible }) =>
                `cursor-pointer border-b-2 px-3 py-2 text-sm capitalize ${isSelected ? 'border-primary text-primary' : 'border-transparent text-muted hover:text-content'} ${isFocusVisible ? 'outline-none ring-2 ring-focus' : ''}`
              }>{id}</Tab>
            ))}
          </TabList>
          <TabPanel id="overview" className="space-y-5 pt-4 outline-none">
            <section>
              <h3 className="mb-3 font-semibold text-content">Package requirements</h3>
              {document.packages.length ? (
                <ul className="flex flex-wrap gap-2">
                  {document.packages.map((packageRequirement) => (
                    <li key={packageRequirement.distribution} className="soft-pill font-mono">
                      {packageRequirement.distribution} {packageRequirement.version_specifier}
                    </li>
                  ))}
                </ul>
              ) : <p className="text-sm text-muted">No package requirements listed.</p>}
            </section>
            <section>
              <h3 className="mb-3 font-semibold text-content">Requirements</h3>
              <AdapterRequirements requirements={document.requirements} emptyText="No output-level requirements." />
            </section>
            <section>
              <h3 className="mb-3 font-semibold text-content">Named surfaces</h3>
              {document.surfaces.length === 0 ? (
                <p className="panel-card-muted text-sm text-muted">No surfaces configured.</p>
              ) : (
                <div className="grid gap-4">
                  {document.surfaces.map((surface) => {
                    const entities = document.entities.filter((entity) => entity.surface_id === surface.id)
                    return (
                      <section key={surface.id} className="rounded-xl border border-line bg-surface-muted p-4">
                        <div className="flex flex-wrap items-center gap-2">
                          <h4 className="font-semibold text-content">{surface.name}</h4>
                          <span className="soft-pill">{surface.status}</span>
                          <span className="soft-pill">{surface.interface}</span>
                        </div>
                        <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-muted">{surface.description || 'No surface description.'}</p>
                        {surface.transports.length ? (
                          <ul className="mt-3 grid gap-2">
                            {surface.transports.map((transport, index) => {
                              const candidate = transport.path || transport.url_template
                              const href = safeHttpLink(candidate, props.runtimeOrigin)
                              return (
                                <li key={`${transport.kind}:${index}`} className="text-sm">
                                  <span className="soft-pill">{transport.kind}</span>
                                  {href ? <a href={href} target="_blank" rel="noreferrer" className="ml-2 break-all text-primary underline">{candidate}</a> : candidate ? <code className="ml-2 break-all text-xs text-content">{candidate}</code> : null}
                                  {transport.command_template ? <HighlightedCodeBlock code={transport.command_template} language="text" className="mt-2" /> : null}
                                </li>
                              )
                            })}
                          </ul>
                        ) : null}
                        <div className="mt-3"><AdapterRequirements requirements={surface.requirements} emptyText="No surface-level requirements." /></div>
                        {entities.length ? (
                          <ul className="mt-4 grid gap-2 sm:grid-cols-2">
                            {entities.map((entity) => (
                              <li key={entity.id}>
                                <button type="button" onClick={() => props.onSelectEntity(entity.id)} className={`w-full rounded-lg border px-3 py-2 text-left ${selectedEntity?.id === entity.id ? 'border-primary/40 bg-primary/10' : 'border-line bg-surface hover:border-primary/30'}`}>
                                  <span className="block text-xs text-muted">{entity.kind}</span>
                                  <span className="mt-1 block font-medium text-content">{entity.title || entity.name}</span>
                                </button>
                              </li>
                            ))}
                          </ul>
                        ) : <p className="mt-3 text-sm text-muted">No entities in this surface.</p>}
                      </section>
                    )
                  })}
                </div>
              )}
            </section>
            {selectedEntity && selectedSurfaceName ? <AdapterEntityPanel key={selectedEntity.id} entity={selectedEntity} surfaceName={selectedSurfaceName} /> : <p className="panel-card-muted text-sm text-muted">Select a surface entity to inspect its contract.</p>}
          </TabPanel>
          <TabPanel id="json" className="pt-4 outline-none">
            <HighlightedCodeBlock code={JSON.stringify(document, null, 2)} language="json" className="max-h-[42rem]" />
          </TabPanel>
        </Tabs>
      </section>
    </div>
  )
}
