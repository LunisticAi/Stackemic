import { Tab, TabList, TabPanel, Tabs } from 'react-aria-components'

import type { AdapterEntity } from '../adapterDocumentation'
import { AdapterRequirements } from './AdapterRequirements'
import { AdapterSchemaView } from './AdapterSchemaView'
import { HighlightedCodeBlock } from './HighlightedCodeBlock'

const entityTabs = ['overview', 'inputs', 'outputs', 'examples', 'json'] as const

function nativeIdentity(entity: AdapterEntity): string {
  const contract = entity.native_contract
  const identity = [contract.method, contract.path, contract.uri, contract.uriTemplate]
    .filter((value): value is string => typeof value === 'string' && value.length > 0)
    .join(' ')
  return identity || entity.name
}

export function AdapterEntityPanel(props: { entity: AdapterEntity; surfaceName: string }) {
  const entity = props.entity

  return (
    <section className="section-card min-w-0">
      <div className="mb-4">
        <div className="panel-heading">{entity.kind}</div>
        <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">{entity.title || entity.name}</h3>
      </div>
      <Tabs defaultSelectedKey="overview">
        <TabList aria-label={`${entity.name} details`} className="flex flex-wrap gap-2 border-b border-line">
          {entityTabs.map((id) => (
            <Tab key={id} id={id} className={({ isSelected, isFocusVisible }) =>
              `cursor-pointer border-b-2 px-3 py-2 text-sm capitalize ${isSelected ? 'border-primary text-primary' : 'border-transparent text-muted hover:text-content'} ${isFocusVisible ? 'outline-none ring-2 ring-focus' : ''}`
            }>
              {id}
            </Tab>
          ))}
        </TabList>
        <TabPanel id="overview" className="space-y-4 pt-4 outline-none">
          <dl className="grid gap-3 sm:grid-cols-2">
            <div><dt className="text-xs text-muted">Native identity</dt><dd className="mt-1 break-words font-mono text-sm text-content">{nativeIdentity(entity)}</dd></div>
            <div><dt className="text-xs text-muted">Surface</dt><dd className="mt-1 text-sm text-content">{props.surfaceName}</dd></div>
            <div><dt className="text-xs text-muted">Origin</dt><dd className="mt-1 text-sm text-content">{entity.origin}</dd></div>
            <div><dt className="text-xs text-muted">Enabled</dt><dd className="mt-1 text-sm text-content">{entity.enabled ? 'Yes' : 'No'}</dd></div>
          </dl>
          <p className="whitespace-pre-wrap text-sm leading-6 text-muted">{entity.description || 'No description provided.'}</p>
          <AdapterRequirements requirements={entity.requirements} />
        </TabPanel>
        <TabPanel id="inputs" className="grid gap-4 pt-4 outline-none xl:grid-cols-2">
          <AdapterSchemaView title="Input schema" schema={entity.input_schema} source={entity.schema_source} emptyText="This entity has no input schema." />
          {entity.kind === 'mcp.tool' && entity.native_contract.inputSchema !== undefined ? (
            <AdapterSchemaView title="Native protocol input" schema={entity.native_contract.inputSchema as AdapterEntity['input_schema']} source="native" emptyText="No native input schema." />
          ) : null}
        </TabPanel>
        <TabPanel id="outputs" className="grid gap-4 pt-4 outline-none xl:grid-cols-2">
          <AdapterSchemaView title="Output schema" schema={entity.output_schema} source={entity.schema_source} emptyText="This entity has no output schema." />
          {entity.kind === 'mcp.tool' && entity.native_contract.outputSchema !== undefined ? (
            <AdapterSchemaView title="Native protocol output" schema={entity.native_contract.outputSchema as AdapterEntity['output_schema']} source="native" emptyText="No native output schema." />
          ) : null}
        </TabPanel>
        <TabPanel id="examples" className="space-y-4 pt-4 outline-none">
          {entity.examples.length ? entity.examples.map((example, index) => (
            <div key={`${example.title}:${index}`} className="section-card">
              <div className="panel-heading">Template example · {example.language}</div>
              <h4 className="mt-1 font-medium text-content">{example.title}</h4>
              {example.placeholders.length ? <p className="mt-2 text-sm text-muted">Placeholders: {example.placeholders.join(', ')}</p> : null}
              <HighlightedCodeBlock code={example.code} language="text" className="mt-3 max-h-96" />
            </div>
          )) : <p className="panel-card-muted text-sm text-muted">No examples for this entity.</p>}
        </TabPanel>
        <TabPanel id="json" className="pt-4 outline-none">
          <HighlightedCodeBlock code={JSON.stringify(entity, null, 2)} language="json" className="max-h-[36rem]" />
        </TabPanel>
      </Tabs>
    </section>
  )
}
