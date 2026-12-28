import { useEffect, useRef, useState } from 'react'
import { Tab, TabList, TabPanel, Tabs } from 'react-aria-components'

import type { AdapterEntity } from '../adapterDocumentation'
import type { DevtoolsViewV5 } from '../devtoolsView'
import { AdapterEntityPanel } from './AdapterEntityPanel'
import { EndpointTransportBadges } from './EndpointTransportBadges'
import { HighlightedCodeBlock } from './HighlightedCodeBlock'
import { SchemaView } from './SchemaView'

function extractPathParams(specPath: string): string[] {
  return Array.from(String(specPath || '').matchAll(/\{(.*?)\}/g), (match) => String(match[1]))
}

function groupEntities(entities: AdapterEntity[], surfaceNames: Map<string, string>) {
  const groups = new Map<string, { surfaceId: string; surfaceName: string; kind: string; entities: AdapterEntity[] }>()
  for (const entity of entities) {
    const key = `${entity.surface_id}\u0000${entity.kind}`
    const group = groups.get(key) || {
      surfaceId: entity.surface_id,
      surfaceName: surfaceNames.get(entity.surface_id) || entity.surface_id,
      kind: entity.kind,
      entities: [],
    }
    group.entities.push(entity)
    groups.set(key, group)
  }
  return Array.from(groups.values()).sort((left, right) =>
    `${left.surfaceId}:${left.kind}`.localeCompare(`${right.surfaceId}:${right.kind}`),
  )
}

export function RequestPanel(props: {
  artifacts: DevtoolsViewV5
  endpointId: string
  onOpenAdapter?: (outputName: string, entityId: string) => void
}) {
  const endpoint = props.artifacts.endpoints[props.endpointId]
  const [selectedEntities, setSelectedEntities] = useState<Record<string, string>>({})
  const [selectedTab, setSelectedTab] = useState('overview')
  const previousEndpointId = useRef(props.endpointId)
  const outputNames = Object.keys(endpoint?.adapter_entity_ids || {}).filter((name) =>
    endpoint?.adapter_entity_ids[name]?.length,
  ).sort((left, right) => left.localeCompare(right))
  const outputNamesKey = outputNames.join('\u0000')
  const entitiesByOutput = Object.fromEntries(outputNames.map((outputName) => {
    const document = props.artifacts.adapter_documents[outputName]
    const ids = new Set(endpoint?.adapter_entity_ids[outputName] || [])
    return [outputName, (document?.entities || []).filter((entity) => ids.has(entity.id))]
  }))
  const selectedTabExists = selectedTab === 'overview' || outputNames.some((name) => selectedTab === `adapter:${name}`)

  useEffect(() => {
    const endpointChanged = previousEndpointId.current !== props.endpointId
    previousEndpointId.current = props.endpointId
    if (endpointChanged) setSelectedTab('overview')
    setSelectedEntities((current) => {
      const next: Record<string, string> = {}
      for (const outputName of outputNames) {
        const entities = entitiesByOutput[outputName]
        if (!entities.length) continue
        const selected = (endpointChanged ? undefined : entities.find((entity) => entity.id === current[outputName])) || entities[0]
        next[outputName] = selected.id
      }
      const unchanged = Object.keys(current).length === Object.keys(next).length &&
        Object.entries(next).every(([outputName, entityId]) => current[outputName] === entityId)
      return unchanged ? current : next
    })
    setSelectedTab((current) => !endpointChanged && (current === 'overview' || outputNames.some((name) => current === `adapter:${name}`)) ? current : 'overview')
  }, [props.endpointId, props.artifacts, endpoint, outputNamesKey])

  if (!endpoint) {
    return <div className="panel-card text-sm text-muted">Endpoint not found. Select another endpoint.</div>
  }

  const pathParams = extractPathParams(endpoint.path)
  const requestSchemaEmptyText =
    endpoint.request_schema_resolved == null && pathParams.length === 0
      ? 'No request input.'
      : 'None'
  const effectiveSelectedTab = previousEndpointId.current === props.endpointId && selectedTabExists ? selectedTab : 'overview'
  return (
    <Tabs key={endpoint.id} selectedKey={effectiveSelectedTab} onSelectionChange={(key) => setSelectedTab(String(key))} className="space-y-5">
      <TabList aria-label={`${endpoint.method} ${endpoint.path} views`} className="flex flex-wrap gap-2 border-b border-line">
        <Tab id="overview" className={({ isSelected, isFocusVisible }) =>
          `cursor-pointer border-b-2 px-3 py-2 text-sm ${isSelected ? 'border-primary text-primary' : 'border-transparent text-muted hover:text-content'} ${isFocusVisible ? 'outline-none ring-2 ring-focus' : ''}`
        }>Overview</Tab>
        {outputNames.map((outputName) => {
          const document = props.artifacts.adapter_documents[outputName]
          const sameTitle = outputNames.filter((name) => props.artifacts.adapter_documents[name]?.title === document?.title).length > 1
          const label = sameTitle ? `${document?.title || outputName} · ${outputName}` : document?.title || outputName
          return (
            <Tab key={outputName} id={`adapter:${outputName}`} className={({ isSelected, isFocusVisible }) =>
              `cursor-pointer border-b-2 px-3 py-2 text-sm ${isSelected ? 'border-primary text-primary' : 'border-transparent text-muted hover:text-content'} ${isFocusVisible ? 'outline-none ring-2 ring-focus' : ''}`
            }>{label}</Tab>
          )
        })}
      </TabList>

      <TabPanel id="overview" className="space-y-6 outline-none">
        <section className="panel-card overflow-hidden border border-primary/25 bg-gradient-to-br from-surface via-surface-muted to-canvas text-content shadow-panel">
          <div className="panel-heading text-primary/80">Endpoint contract</div>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <EndpointTransportBadges
              method={endpoint.method}
              adapterExposure={endpoint.adapter_exposure}
              size="regular"
              tone="hero"
            />
            <h2 className="min-w-0 text-3xl font-semibold tracking-tight text-content">{endpoint.path}</h2>
          </div>
          {endpoint.summary ? <p className="mt-4 text-base text-content">{endpoint.summary}</p> : null}
          {endpoint.description ? <p className="mt-3 whitespace-pre-wrap text-sm leading-6 text-muted">{endpoint.description}</p> : null}
          <div className="mt-5 flex flex-wrap gap-2">
            <span className="stat-chip">Stack: {endpoint.stack_id}</span>
            <span className="stat-chip">Method: {endpoint.method_name}</span>
            <span className="stat-chip">Model: {endpoint.model_id || 'None'}</span>
            {endpoint.source_model_id && endpoint.source_model_id !== endpoint.model_id ? <span className="stat-chip">Source: {endpoint.source_model_id}</span> : null}
            {endpoint.autostart?.length ? <span className="stat-chip">Starts: {endpoint.autostart.join(', ')}</span> : null}
            {endpoint.tags.map((tag) => <span key={tag} className="soft-pill border-primary/20 bg-primary/10 text-content">#{tag}</span>)}
          </div>
        </section>

        <section className="grid gap-4 xl:grid-cols-2">
          <SchemaView title="Request Schema (Resolved)" schema={endpoint.request_schema_resolved} emptyText={requestSchemaEmptyText} />
          <SchemaView title="Response Schema (Resolved)" schema={endpoint.response_schema_resolved} />
        </section>
        <section className="space-y-4">
          <div><div className="panel-heading">Developer tooling</div><h3 className="mt-1 text-lg font-semibold tracking-tight text-content">Code Snippets</h3></div>
          <div className="grid gap-4 xl:grid-cols-2">
            <div className="section-card"><h4 className="font-medium text-content">JavaScript</h4><HighlightedCodeBlock code={endpoint.snippets.javascript} language="javascript" className="mt-3 max-h-[32rem]" /></div>
            <div className="section-card"><h4 className="font-medium text-content">Python</h4><HighlightedCodeBlock code={endpoint.snippets.python} language="python" className="mt-3 max-h-[32rem]" /></div>
          </div>
        </section>
      </TabPanel>

      {outputNames.map((outputName) => {
        const entities = entitiesByOutput[outputName]
        const document = props.artifacts.adapter_documents[outputName]
        const surfaceNames = new Map(document.surfaces.map((surface) => [surface.id, surface.name]))
        const groups = groupEntities(entities, surfaceNames)
        const selectedEntity = entities.find((entity) => entity.id === selectedEntities[outputName]) || entities[0]
        return (
          <TabPanel key={outputName} id={`adapter:${outputName}`} className="space-y-4 outline-none">
            <header className="section-card">
              <div className="panel-heading">{props.artifacts.adapter_documents[outputName].title}</div>
              <p className="mt-2 text-sm leading-6 text-muted">{props.artifacts.adapter_documents[outputName].description}</p>
            </header>
            {groups.length ? groups.map((group) => (
              <section key={`${group.surfaceId}:${group.kind}`} className="section-card">
                <div className="flex flex-wrap items-center gap-2"><h3 className="font-semibold text-content">{group.surfaceName}</h3><span className="soft-pill">{group.kind}</span></div>
                <ul className="mt-3 flex flex-wrap gap-2">
                  {group.entities.map((entity) => (
                    <li key={entity.id}>
                      <button type="button" aria-pressed={selectedEntity?.id === entity.id} onClick={() => setSelectedEntities((current) => ({ ...current, [outputName]: entity.id }))} className={`rounded-lg border px-3 py-2 text-left ${selectedEntity?.id === entity.id ? 'border-primary/40 bg-primary/10' : 'border-line bg-surface-muted hover:border-primary/30'}`}>
                        <span className="block text-xs text-muted">{entity.kind}</span><span className="block font-medium text-content">{entity.title || entity.name}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </section>
            )) : <p className="panel-card-muted text-sm text-muted">No matching adapter entities for this endpoint.</p>}
            {selectedEntity ? (
              <>
                {props.onOpenAdapter ? <button type="button" className="soft-pill hover:text-primary" onClick={() => props.onOpenAdapter!(outputName, selectedEntity.id)}>Open in Adapters</button> : null}
                <AdapterEntityPanel
                  key={selectedEntity.id}
                  entity={selectedEntity}
                  surfaceName={surfaceNames.get(selectedEntity.surface_id) || selectedEntity.surface_id}
                />
              </>
            ) : null}
          </TabPanel>
        )
      })}
    </Tabs>
  )
}
