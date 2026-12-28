import { describe, expect, it } from 'vitest'

import { assertDevtoolsViewV5 } from '../src/devtoolsView'
import { getDemoArtifact } from '../src/mockArtifacts'
import { cloneAsMutableRecord, REMOVED, setAtPath, type MutableRecord } from './mutableRecord'

type Path = (string | number)[]
type Case = [path: Path, value: unknown, message: string]

const ENDPOINT = 'Billing.create_invoice'
const MODEL = 'demo_exhaustive:Billing'

/** The demo payload with one entry in each optional collection. */
function validView(): MutableRecord {
  const view = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
  const scope = { kind: 'app', id: 'app', name: 'Demo', stack_name: null }
  view.plugins = {
    cache: {
      id: 'cache', name: 'Cache', class_name: 'CachePlugin', module: 'demo.cache', source: 'explicit', scope,
      contribution_kinds: ['middleware'], adapter_extensions: {}, options: {},
      requirements: [{ kind: 'capability', name: 'store', required: true, reason: 'Keeps the entries.' }],
    },
    ...(view.plugins as MutableRecord),
  }
  view.plugin_states = [{
    identity: 'cache', scope: { ...scope }, status: 'ready', source: 'explicit', distribution: null, entry_point: null,
    reason: 'Ready.', plugin: 'cache',
  }]
  view.plugin_diagnostics = [{
    code: 'demo', plugin: 'cache', scope: 'app', status: 'ready', reason: 'Demo.', behavior: 'None.',
    remedy: 'None.', locations: ['app.py'],
  }]
  view.applications = {
    admin: { name: 'admin', mode: 'merge', mount_path: '/admin', project_key: 'admin', runtime_status: 'ready' },
  }
  return structuredClone(view)
}

function expectRejection(path: Path, value: unknown, message: string): void {
  const view = validView()
  setAtPath(view, path, value)
  expect(() => assertDevtoolsViewV5(view)).toThrow(message)
}

/** Change each copy of an exposure, because the payload keeps it on the endpoint and in the index. */
function expectExposureRejection(field: Path, value: unknown, message: string, output = 'starlette'): void {
  const view = validView()
  setAtPath(view, ['endpoints', ENDPOINT, 'adapter_exposure', output, 0, ...field], value)
  setAtPath(view, ['endpoint_exposure', ENDPOINT, output, 0, ...field], value)
  expect(() => assertDevtoolsViewV5(view)).toThrow(message)
}

const name = ([path, value]: Case): string => {
  const shown = value === REMOVED ? 'removed' : JSON.stringify(value)
  return `${path.join('.')} = ${shown}`
}
const cases = (entries: Case[]) => entries.map((entry) => [name(entry), ...entry] as const)

describe('DevTools view rejections', () => {
  it('accepts the payload that the cases change', () => {
    expect(() => assertDevtoolsViewV5(validView())).not.toThrow()
  })

  it.each([null, 'view', []])('rejects the payload %j', (payload) => {
    expect(() => assertDevtoolsViewV5(payload)).toThrow('Invalid DevTools view payload.')
  })

  it.each(cases([
    [['generated_at'], ' ', 'Missing generated_at'],
    [['primary_adapter_output'], '', 'Missing primary_adapter_output'],
    [['primary_adapter_output'], 'absent', 'Primary adapter output has no configured adapter.'],
    ...['adapters', 'adapter_documents', 'plugins', 'plugin_states', 'plugin_diagnostics', 'endpoints', 'models',
      'stacks', 'route_endpoint_ids', 'endpoint_exposure',
    ].map((field): Case => [[field], REMOVED, `Missing ${field}`]),
    [['applications'], [], 'Invalid applications'],
    [['adapter_documents', 'starlette'], REMOVED, 'Adapter document outputs do not match configured adapters.'],
    [['endpoint_exposure', 'absent'], {}, 'Endpoint exposure has unknown endpoint: absent'],
  ]))('rejects the view when %s', (_name, path, value, message) => expectRejection(path, value, message))

  it.each(cases([
    [['adapters', 'starlette'], null, 'Adapter payload invalid: starlette'],
    [['adapters', 'starlette', 'output_name'], '', 'Adapter missing output_name: starlette'],
    [['adapters', 'starlette', 'adapter_name'], 1, 'Adapter missing adapter_name: starlette'],
    [['adapters', 'starlette', 'is_primary'], 'yes', 'Adapter missing is_primary: starlette'],
    [['adapters', 'starlette', 'transports'], [1], 'Adapter transports invalid: starlette'],
    [['adapters', 'starlette', 'metadata'], [], 'Adapter metadata invalid: starlette'],
  ]))('rejects the adapter when %s', (_name, path, value, message) => expectRejection(path, value, message))

  it.each(cases([
    [[], null, 'payload invalid'],
    [['id'], '', 'missing id'],
    [['name'], '', 'missing name'],
    [['class_name'], '', 'missing class_name'],
    [['module'], '', 'missing module'],
    [['source'], 'guess', 'source invalid'],
    [['scope'], null, 'missing scope'],
    [['scope', 'kind'], '', 'scope.kind invalid'],
    [['scope', 'id'], '', 'scope.id invalid'],
    [['scope', 'name'], '', 'scope.name invalid'],
    [['scope', 'stack_name'], 1, 'scope.stack_name invalid'],
    [['contribution_kinds'], 'middleware', 'contribution_kinds invalid'],
    [['adapter_extensions'], [], 'adapter_extensions invalid'],
    [['options'], [], 'options invalid'],
    [['requirements'], {}, 'requirements invalid'],
    [['requirements', 0], null, 'requirements[0] invalid'],
    [['requirements', 0, 'kind'], ' ', 'requirements[0].kind invalid'],
    [['requirements', 0, 'name'], ' ', 'requirements[0].name invalid'],
    [['requirements', 0, 'required'], 1, 'requirements[0].required invalid'],
    [['requirements', 0, 'reason'], null, 'requirements[0].reason invalid'],
  ]))('rejects the plugin application when %s', (_name, path, value, message) => {
    expectRejection(['plugins', 'cache', ...path], value, `Plugin application ${message}: cache`)
  })

  it.each(cases([
    [[], null, 'invalid'],
    [['identity'], '', 'identity invalid'],
    [['scope'], null, 'scope invalid'],
    [['scope', 'kind'], 'model', 'scope.kind invalid'],
    [['scope', 'id'], '', 'scope.id invalid'],
    [['scope', 'name'], '', 'scope.name invalid'],
    [['scope', 'stack_name'], 1, 'scope.stack_name invalid'],
    [['status'], 'unknown', 'status invalid'],
    [['source'], 'default', 'source invalid'],
    [['distribution'], 1, 'distribution invalid'],
    [['entry_point'], 1, 'entry_point invalid'],
    [['reason'], null, 'reason invalid'],
    [['plugin'], 1, 'plugin invalid'],
  ]))('rejects the plugin state when %s', (_name, path, value, message) => {
    expectRejection(['plugin_states', 0, ...path], value, `Plugin state ${message}: 0`)
  })

  it.each(cases([
    [[], null, 'invalid'],
    ...['code', 'plugin', 'scope', 'status', 'reason', 'behavior', 'remedy']
      .map((field): Case => [[field], '', `${field} invalid`]),
    [['locations'], [1], 'locations invalid'],
  ]))('rejects the plugin diagnostic when %s', (_name, path, value, message) => {
    expectRejection(['plugin_diagnostics', 0, ...path], value, `Plugin diagnostic ${message}: 0`)
  })

  it.each(cases([
    [[], null, 'payload invalid'],
    [['name'], 'other', 'name mismatch'],
    [['mode'], 'replace', 'mode invalid'],
    [['mount_path'], 1, 'mount_path invalid'],
    [['project_key'], '', 'project_key invalid'],
    [['runtime_status'], '', 'runtime_status invalid'],
  ]))('rejects the application when %s', (_name, path, value, message) => {
    expectRejection(['applications', 'admin', ...path], value, `Application ${message}: admin`)
  })

  it.each(cases([
    [[], null, `Invalid endpoint payload: ${ENDPOINT}`],
    [['id'], '', `Endpoint missing id: ${ENDPOINT}`],
    [['id'], 'other', `Endpoint ID does not match index: ${ENDPOINT}`],
    [['summary'], 1, `Endpoint missing summary: ${ENDPOINT}`],
    [['description'], 1, `Endpoint missing description: ${ENDPOINT}`],
    ...['method', 'path', 'stack_id', 'method_name'].map((field): Case => [[field], '', `Endpoint missing ${field}: ${ENDPOINT}`]),
    ...['tags', 'request_schema_resolved', 'response_schema_resolved', 'adapter_exposure', 'adapter_entity_ids', 'snippets']
      .map((field): Case => [[field], REMOVED, `Endpoint missing ${field}: ${ENDPOINT}`]),
    ...[1, ' '].flatMap((value): Case[] => [
      [['model_id'], value, `Endpoint missing model_id: ${ENDPOINT}`],
      [['source_model_id'], value, `Endpoint source_model_id invalid: ${ENDPOINT}`],
    ]),
    [['adapter_entity_ids', 'fastmcp'], REMOVED, `Endpoint missing adapter_entity_ids: ${ENDPOINT}.fastmcp`],
    [['adapter_entity_ids', 'fastmcp'], [1], `Endpoint adapter_entity_ids invalid: ${ENDPOINT}.fastmcp`],
    [['adapter_entity_ids', 'fastmcp'], ['a', 'a'], `Endpoint adapter_entity_ids has duplicates: ${ENDPOINT}.fastmcp`],
    [['adapter_entity_ids', 'fastmcp'], ['a'], `Endpoint adapter_entity_ids has an unknown entity: ${ENDPOINT}.fastmcp`],
    [['adapter_entity_ids', 'fastmcp'], [], `Endpoint adapter_entity_ids references do not match documentation: ${ENDPOINT}.fastmcp`],
    [['adapter_exposure', 'extra'], [], `Endpoint exposure index differs from endpoint: ${ENDPOINT}`],
  ]))('rejects the endpoint when %s', (_name, path, value, message) => {
    expectRejection(['endpoints', ENDPOINT, ...path], value, message)
  })

  it('rejects an endpoint without an entry in the exposure index', () => {
    expectRejection(['endpoint_exposure', ENDPOINT], REMOVED, `Endpoint exposure index invalid: ${ENDPOINT}`)
  })

  it.each(cases([
    [['route_id'], '', 'route_id invalid'],
    [['route_id'], 'absent', 'route_id unknown'],
    ...['output_name', 'adapter_name', 'surface_name'].map((field): Case => [[field], '', `${field} invalid`]),
    [['visible'], 1, 'visible invalid'],
    ...['kind', 'name', 'description'].map((field): Case => [[field], 1, `${field} invalid`]),
    [['tags'], [1], 'tags invalid'],
    [['metadata'], null, 'documentation_entity_id invalid'],
    [['metadata', 'documentation_entity_id'], '', 'documentation_entity_id invalid'],
    [['metadata', 'documentation_entity_id'], REMOVED, 'documentation_entity_id invalid'],
  ]))('rejects the exposure when %s', (_name, path, value, message) => {
    expectExposureRejection(path, value, `Adapter exposure ${message}: ${ENDPOINT}.starlette.0`)
  })

  it.each(cases([
    [['output_name'], 'fastmcp', 'ownership invalid'],
    [['surface_name'], 'other', 'documentation reference invalid'],
    [['kind'], 'unknown', 'documentation reference invalid'],
    [['kind'], 'websocket', 'documentation reference invalid'],
    [['metadata', 'documentation_entity_id'], 'absent', 'documentation reference invalid'],
    [['metadata', 'http_method'], 'TRACE', 'native identity invalid'],
    [['metadata', 'path'], '/other', 'native identity invalid'],
  ]))('rejects the exposure reference when %s', (_name, path, value, message) => {
    expectExposureRejection(path, value, `Endpoint exposure ${message}: ${ENDPOINT}.starlette.0`)
  })

  it.each(cases([
    [[], null, 'payload invalid'],
    [['kind'], 1, 'kind invalid'],
    [['plugin_name'], 1, 'plugin_name invalid'],
    ...['fields', 'indexes', 'enums', 'namespaces', 'stack_ids', 'endpoint_ids']
      .map((field): Case => [[field], REMOVED, `missing ${field}`]),
    [['schemas', 'input'], 1, 'schemas.input invalid'],
    [['schemas', 'output'], 1, 'schemas.output invalid'],
  ]))('rejects the model when %s', (_name, path, value, message) => {
    expectRejection(['models', MODEL, ...path], value, `Model ${message}: ${MODEL}`)
  })

  it.each(cases([
    [[], null, 'payload invalid'],
    [['kind'], 1, 'kind invalid'],
    [['primary_model_id'], '', 'missing primary_model_id'],
    ...['model_ids', 'plugin_application_ids', 'endpoint_ids'].map((field): Case => [[field], REMOVED, `missing ${field}`]),
    [['surface_ids'], {}, 'surface_ids invalid'],
  ]))('rejects the stack when %s', (_name, path, value, message) => {
    expectRejection(['stacks', MODEL, ...path], value, `Stack ${message}: ${MODEL}`)
  })
})
