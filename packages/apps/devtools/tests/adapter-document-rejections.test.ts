import { describe, expect, it } from 'vitest'

import { adapterDocumentationId, assertAdapterDocument, type AdapterEntityKind } from '../src/adapterDocumentation'
import { cloneAsMutableRecord, REMOVED, setAtPath, type MutableRecord } from './mutableRecord'

type Path = (string | number)[]
type Case = [path: Path, value: unknown, message: string]

const OUTPUT = 'demo'
const SURFACE = 'primary'
const SURFACE_ID = adapterDocumentationId(OUTPUT, SURFACE)
const ROUTE = 'Billing.create'
const PARAMETER = {
  name: 'amount', kind: 'option', opts: ['--amount'], secondary_opts: [], required: true, nargs: 1, multiple: false,
  is_flag: false, type: 'integer', choices: null, default: null, default_is_dynamic: false, help: null,
}

const NATIVE: Record<AdapterEntityKind, { identity: string; contract: MutableRecord }> = {
  'http.operation': { identity: 'POST /billing', contract: { method: 'POST', path: '/billing', operation: {}, components: {} } },
  'websocket.channel': { identity: '/live', contract: { path: '/live', direction: 'bidirectional', route: {} } },
  'mcp.tool': { identity: 'create', contract: { name: 'create', inputSchema: { type: 'object' }, outputSchema: true } },
  'mcp.resource': { identity: 'demo://a', contract: { name: 'a', uri: 'demo://a' } },
  'mcp.resource-template': { identity: 'demo://{id}', contract: { name: 'a', uriTemplate: 'demo://{id}' } },
  'mcp.prompt': { identity: 'ask', contract: { name: 'ask', arguments: [{ name: 'topic', required: true }] } },
  'cli.command': {
    identity: adapterDocumentationId('billing', 'create'),
    contract: { path: ['billing', 'create'], help: null, parameters: [PARAMETER], output_format: 'json' },
  },
  'openapi.document': {
    identity: '/openapi.json',
    contract: { document_path: '/openapi.json', dashboard_path: '/docs', title: 'Demo', target_base_url: null },
  },
  'webmcp.tool': { identity: 'create', contract: { name: 'create', endpoint_id: 'Billing', title: null, description: '' } },
}
const KINDS = Object.keys(NATIVE) as AdapterEntityKind[]

const REQUIREMENT = {
  id: 'store', kind: 'plugin', title: 'Store', description: '', required: true, status: 'satisfied', evidence: null,
  remediation: null, plugin_ids: ['cache'],
}

function validDocument(kind: AdapterEntityKind = 'http.operation'): MutableRecord {
  const { identity, contract } = NATIVE[kind]
  const entityId = adapterDocumentationId(OUTPUT, SURFACE, kind, identity)
  return cloneAsMutableRecord({
    version: 1, output_name: OUTPUT, adapter_name: OUTPUT, title: 'Demo', description: '', status: 'configured',
    catalog_scope: 'managed', packages: [{ distribution: 'demo', version_specifier: '>=1' }], requirements: [REQUIREMENT],
    surfaces: [{
      id: SURFACE_ID, name: SURFACE, interface: 'demo', description: '', status: 'configured', requirements: [],
      transports: [{ kind: 'http', path: '/', url_template: null, command_template: null }], entity_ids: [entityId],
    }],
    entities: [{
      id: entityId, surface_id: SURFACE_ID, route_id: ROUTE, kind, origin: 'endpoint', name: 'create', title: null,
      description: '', enabled: true, requirements: [], input_schema: {}, output_schema: null, schema_source: 'core',
      native_contract: contract, examples: [{ title: 'Call', language: 'sh', code: 'demo', placeholders: [] }],
    }],
  })
}

function check(document: unknown): void {
  assertAdapterDocument(document, OUTPUT, OUTPUT, { [ROUTE]: 'Billing' }, new Set(['cache']))
}

function expectRejection(path: Path, value: unknown, message: string, kind?: AdapterEntityKind): void {
  const document = validDocument(kind)
  setAtPath(document, path, value)
  expect(() => check(document)).toThrow(`Invalid adapter documentation at ${message}`)
}

const name = ([path, value]: Case): string => {
  const shown = value === REMOVED ? 'removed' : typeof value === 'number' ? String(value) : JSON.stringify(value)
  return `${path.join('.')} = ${shown}`
}
const cases = (entries: Case[]) => entries.map((entry) => [name(entry), ...entry] as const)

describe('adapter document rejections', () => {
  it.each(KINDS)('accepts a document with one %s entity', (kind) => {
    expect(() => check(validDocument(kind))).not.toThrow()
  })

  it('rejects values that are not JSON objects', () => {
    expect(() => check(null)).toThrow('$: expected document object')
    const cyclicRecord: MutableRecord = {}
    cyclicRecord.self = cyclicRecord
    expect(() => check(cyclicRecord)).toThrow('cyclic JSON value')
    const cyclicList: unknown[] = []
    cyclicList.push(cyclicList)
    expect(() => check({ list: cyclicList })).toThrow('cyclic JSON value')
    expect(() => check({ count: Number.POSITIVE_INFINITY })).toThrow('expected finite JSON number')
  })

  it.each(cases([
    [['extra'], 1, '$: missing or unknown fields'],
    [['version'], 2, '$.version: unsupported document version'],
    [['title'], 1, '$.title: expected string'],
    [['status'], 'ready', '$.status: invalid status'],
    [['status'], 'unconfigured', '$.status: unconfigured output cannot contain surfaces or entities'],
    [['catalog_scope'], 'all', '$.catalog_scope: unsupported catalog scope'],
    [['packages'], {}, '$.packages: expected package array'],
    [['packages', 0], 'demo', '$.packages[0]: expected package object'],
    [['packages', 1], { distribution: 'demo', version_specifier: '' }, '$.packages[1]: duplicate package requirement'],
    [['surfaces'], {}, '$: expected surfaces and entities arrays'],
    [['requirements'], {}, '$.requirements: expected requirements array'],
    [['requirements', 0], 1, '$.requirements[0]: expected requirement object'],
    [['requirements', 1], REQUIREMENT, '$.requirements[1]: duplicate requirement identity'],
    [['requirements', 0, 'kind'], 'other', '$.requirements[0].kind: unsupported requirement kind'],
    [['requirements', 0, 'status'], 'other', '$.requirements[0].status: unsupported requirement status'],
    [['requirements', 0, 'required'], 1, '$.requirements[0].required: expected boolean'],
    [['requirements', 0, 'plugin_ids'], [1], '$.requirements[0].plugin_ids: expected string array'],
    [['requirements', 0, 'plugin_ids'], ['cache', 'cache'], '$.requirements[0].plugin_ids: duplicate reference'],
  ]))('rejects the document when %s', (_name, path, value, message) => expectRejection(path, value, message))

  it.each(cases([
    [[], 1, ': expected surface object'],
    [['name'], 'other', ': invalid or duplicate surface identity'],
    [['status'], 'ready', '.status: invalid surface status'],
    [['transports'], {}, '.transports: expected transports array'],
    [['transports', 0], 1, '.transports[0]: expected transport object'],
    [['transports', 0, 'kind'], 'pigeon', '.transports[0].kind: unsupported transport kind'],
  ]))('rejects the surface when %s', (_name, path, value, message) => {
    expectRejection(['surfaces', 0, ...path], value, `$.surfaces[0]${message}`)
  })

  it('rejects a surface that does not list its entities', () => {
    expectRejection(['surfaces', 0, 'entity_ids'], [], '$.surfaces: surface entity references do not match ownership')
  })

  it.each(cases([
    [[], 1, ': expected entity object'],
    [['kind'], 'other', '.kind: unsupported entity kind'],
    [['origin'], 'other', '.origin: unsupported entity origin'],
    [['origin'], 'infrastructure', ': route ownership does not match origin'],
    [['enabled'], 1, '.enabled: expected boolean'],
    [['schema_source'], 'other', '.schema_source: invalid schema source'],
    [['input_schema'], 'text', '.input_schema: expected object, boolean, or null schema'],
    [['examples'], {}, '.examples: expected examples array'],
    [['examples', 0], 1, '.examples[0]: expected example object'],
    [['native_contract'], 1, '.native_contract: expected native contract object'],
    [['surface_id'], 'absent', '.surface_id: unknown surface reference'],
    [['id'], 'other', ': invalid or duplicate entity identity'],
  ]))('rejects the entity when %s', (_name, path, value, message) => {
    expectRejection(['entities', 0, ...path], value, `$.entities[0]${message}`)
  })

  const native: [AdapterEntityKind, Path, unknown, string][] = [
    ['http.operation', ['method'], REMOVED, '.method: missing native contract field'],
    ['http.operation', ['operation'], 1, ': invalid HTTP operation contract'],
    ['websocket.channel', ['direction'], 'in', ': invalid WebSocket contract'],
    ['mcp.tool', ['inputSchema'], 'text', '.inputSchema: invalid MCP input schema'],
    ['mcp.prompt', ['arguments'], {}, '.arguments: invalid MCP prompt arguments'],
    ['mcp.prompt', ['arguments', 0], 1, '.arguments[0]: expected MCP prompt argument'],
    ['mcp.prompt', ['arguments', 0, 'required'], 1, '.arguments[0].required: expected boolean'],
    ['webmcp.tool', ['endpoint_id'], 'Other', ': tool endpoint does not match route'],
    ['cli.command', ['help'], 1, '.help: expected nullable string'],
    ['cli.command', ['parameters'], {}, '.parameters: expected parameter array'],
    ['cli.command', ['parameters', 0], 1, '.parameters[0]: expected CLI parameter object'],
    ['cli.command', ['parameters', 0, 'kind'], 'flag', '.parameters[0].kind: invalid CLI parameter kind'],
    ['cli.command', ['parameters', 0, 'required'], 1, '.parameters[0].required: expected boolean'],
    ['cli.command', ['parameters', 0, 'nargs'], 1.5, '.parameters[0].nargs: expected integer'],
    ['cli.command', ['parameters', 0, 'choices'], 'a', '.parameters[0].choices: expected array or null'],
    ['cli.command', ['parameters', 0, 'help'], 1, '.parameters[0].help: expected nullable string'],
  ]
  it.each(native)('rejects the %s contract when %j = %j', (kind, path, value, message) => {
    expectRejection(['entities', 0, 'native_contract', ...path], value, `$.entities[0].native_contract${message}`, kind)
  })

  it('rejects a dynamic CLI default that has a value', () => {
    const document = validDocument('cli.command')
    const parameter: Path = ['entities', 0, 'native_contract', 'parameters', 0]
    setAtPath(document, [...parameter, 'default_is_dynamic'], true)
    expect(() => check(document)).not.toThrow()
    setAtPath(document, [...parameter, 'default'], 1)
    expect(() => check(document)).toThrow('dynamic default must be null')
  })
})
