import { EventEmitter } from 'node:events'

import { afterEach, describe, expect, it, vi } from 'vitest'

import { CLIENTS_INDEX, clientsCacheMock } from '../helpers/clients-cache-mock.js'

function createStrictArtifacts(extra: Record<string, unknown> = {}) {
  const artifact = {
    version: 3,
    generated_at: new Date().toISOString(),
    application: { id: 'test-app', root: '/tmp/test-app' },
    applications: {},
    base_url: '/api',
    endpoints: {
      'Users.list': {
        id: 'Users.list',
        method: 'GET',
        path: '/api/users',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'test:Users': {
        export_name: 'Users',
        model_name: 'Users',
        module: 'test',
        methods: {
          list: {
            endpoint_id: 'Users.list',
            http_method: 'GET',
            path: '/api/users',
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: {
      Users: 'test:Users',
    },
    models: {
      'test:Users': {
        name: 'Users',
        module: 'test',
      },
    },
    schemas: {},
    ...extra,
  }
  const stacks = Object.fromEntries(
    Object.entries(artifact.stacks).map(([stackId, stackRaw]) => {
      const stack = stackRaw as Record<string, any>
      return [
        stackId,
        {
          primary_model_id: stackId,
          model_ids: [stackId],
          constellation_ids: [],
          surface_ids: [],
          endpoint_ids: Object.values(stack.methods ?? {}).map(
            (method: any) => method.endpoint_id,
          ),
          ...stack,
        },
      ]
    }),
  )
  return {
    ...artifact,
    endpoints: Object.fromEntries(
      Object.entries(artifact.endpoints).map(([endpointId, endpoint]) => [
        endpointId,
        {
          response_transport: 'json',
          stream_item_schema: null,
          ...(endpoint as Record<string, unknown>),
        },
      ]),
    ),
    stacks,
  }
}

describe('Vite Plugin - project-key cache mode', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.doUnmock('../../src/cache.js')
    vi.resetModules()
  })

  it('requires an explicit projectKey', async () => {
    const { stackemic } = await import('../../src/plugins/vite.js')

    expect(() => stackemic({ projectKey: '' as never })).toThrow(
      'Stackemic Vite plugin requires `projectKey`. Configure stackemic({ projectKey: "my-app" }).'
    )
  })

  it('creates a plugin with strict virtual module IDs', async () => {
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => []),
      loadArtifactJson: vi.fn(async () => null),
    }))
    const { stackemic } = await import('../../src/plugins/vite.js')

    const plugin = stackemic({ projectKey: 'demo' })
    expect(plugin.name).toBe('stackemic:virtual')
    expect((plugin as any).resolveId('virtual:stackemic')).toBe('/@id/virtual:stackemic')
    expect((plugin as any).resolveId('stackemic')).toBe('/@id/virtual:stackemic')
  })

  it('loads the freshest cached artifacts by project key', async () => {
    const cache = clientsCacheMock(() =>
      createStrictArtifacts({ generated_at: '2026-04-15T10:00:00Z' }),
    )

    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/stale',
          meta: { project_key: 'demo', updated_at: '2026-04-15T09:00:00Z', artifacts: {} },
        },
        {
          directory: '/tmp/fresh',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...cache,
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo' })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })
    const content = await (plugin as any).load('/@id/virtual:stackemic')

    expect(content).toContain('export const Users = stackemic.stacks["test:Users"]')
    expect(content).toContain('export const apps = stackemic.apps')
    expect(cache.loadArtifactJson).toHaveBeenCalledTimes(1)
    expect(cache.loadArtifactJson).toHaveBeenCalledWith(
      expect.objectContaining({ directory: '/tmp/fresh' }),
      'clients'
    )
    expect(cache.readJsonFile).toHaveBeenCalledWith('/tmp/fresh/stackemic.artifacts.json')
  })

  it('loads the client that the plugin option names', async () => {
    const cache = clientsCacheMock(() => createStrictArtifacts({ base_url: '/browser-api' }), {
      version: 1,
      default: 'demo',
      clients: { demo: 'stackemic.artifacts.json', browser: 'clients/browser.artifacts.json' },
    })
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...cache,
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo', client: ' browser ' })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })

    expect(cache.readJsonFile).toHaveBeenCalledWith('/tmp/project/clients/browser.artifacts.json')
  })

  it('fails at config when the named client is not defined', async () => {
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...clientsCacheMock(() => createStrictArtifacts()),
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo', client: 'missing', startupMaxWaitMs: 0 })

    await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).rejects.toThrow(
      'Stackemic client "missing" is not defined for projectKey "demo". Defined clients: demo.'
    )
  })

  it('waits for a named client that the index does not define yet', async () => {
    const cache = clientsCacheMock(() => createStrictArtifacts())
    const withBrowser = {
      version: 1,
      default: 'demo',
      clients: { demo: 'stackemic.artifacts.json', browser: 'clients/browser.artifacts.json' },
    }
    cache.loadArtifactJson
      .mockImplementationOnce(async () => CLIENTS_INDEX)
      .mockImplementation(async () => withBrowser)
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...cache,
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({
      projectKey: 'demo',
      client: 'browser',
      startupMaxWaitMs: 5000,
      retryDelayMs: 0,
      verbose: false,
    })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })

    expect(cache.loadArtifactJson).toHaveBeenCalledTimes(2)
    expect(cache.readJsonFile).toHaveBeenCalledWith('/tmp/project/clients/browser.artifacts.json')
  })

  it('passes declared client plugins into the generated Stackemic client', async () => {
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...clientsCacheMock(() => createStrictArtifacts()),
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const { StackemicTanstack } = await import('@lunisticai/stackemic-tanstack')
    const plugin = stackemic({ projectKey: 'demo', plugins: [StackemicTanstack] })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })
    const content = await (plugin as any).load('/@id/virtual:stackemic')

    expect(content).toContain(
      'import { StackemicTanstack as __stackemicClientPlugin0 } from "@lunisticai/stackemic-tanstack"'
    )
    expect(content).toContain("from '@lunisticai/stackemic/browser'")
    expect(content).toContain('export function createStackemic(options = {})')
    expect(content).toContain('plugins: [__stackemicClientPlugin0]')
    expect(content).toContain('export const stackemic = createStackemic()')
    expect(content).not.toContain('export const sync')
    expect(content).toContain('export const queryOptions = stackemic.queryOptions')
    expect(content).toContain('export const mutationOptions = stackemic.mutationOptions')

    const { generateDeclarationsFromArtifacts } = await import('../../src/plugins/vite.js')
    const declarations = generateDeclarationsFromArtifacts(createStrictArtifacts(), [StackemicTanstack])
    expect(declarations).toContain('export function createStackemic')
    expect(declarations).not.toContain('export const sync')
    expect(declarations).toContain('export const queryOptions')
    expect(declarations).toContain('StackemicTanstackPluginResult')
  })

  it('serializes WebMCP surface options and declarations', async () => {
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...clientsCacheMock(() => createStrictArtifacts()),
    }))

    const { stackemic, generateDeclarationsFromArtifacts } = await import('../../src/plugins/vite.js')
    const { webmcp } = await import('@lunisticai/stackemic-webmcp')
    const clientPlugin = webmcp({ surface: 'admin', exposedTo: ['https://agent.example'] })
    const plugin = stackemic({ projectKey: 'demo', plugins: [clientPlugin] })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })
    const content = await (plugin as any).load('/@id/virtual:stackemic')

    expect(content).toContain(
      'import { webmcp as __stackemicClientPlugin0 } from "@lunisticai/stackemic-webmcp"'
    )
    expect(content).toContain(
      '__stackemicClientPlugin0({"surface":"admin","exposedTo":["https://agent.example"]})'
    )
    expect(content).toContain('export const webmcp = stackemic.webmcp')

    const declarations = generateDeclarationsFromArtifacts(createStrictArtifacts(), [clientPlugin])
    expect(declarations).toContain('StackemicWebMCPPluginResult')
    expect(declarations).toContain('export const webmcp: StackemicGeneratedBundle["webmcp"]')
  })

  it('generates byte-stable virtual code for unchanged artifacts', async () => {
    const artifacts = createStrictArtifacts()
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...clientsCacheMock(() => artifacts),
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const firstPlugin = stackemic({ projectKey: 'demo', verbose: false })
    const secondPlugin = stackemic({ projectKey: 'demo', verbose: false })
    await (firstPlugin as any).config({}, { command: 'build', mode: 'production' })
    await (secondPlugin as any).config({}, { command: 'build', mode: 'production' })

    const first = await (firstPlugin as any).load('/@id/virtual:stackemic')
    const second = await (secondPlugin as any).load('/@id/virtual:stackemic')

    expect(second).toBe(first)
    expect(first).toContain('// Generated by @lunisticai/stackemic. Do not edit.')
  })

  it('generates byte-stable virtual code across fresh cache generations', async () => {
    const generations = [
      { ...createStrictArtifacts({ generated_at: '2026-04-15T10:00:00Z' }), etag: 'first-cache' },
      { ...createStrictArtifacts({ generated_at: '2026-04-15T11:00:00Z' }), etag: 'second-cache' },
    ]
    const cache = clientsCacheMock(() => generations.shift())
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...cache,
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const firstPlugin = stackemic({ projectKey: 'demo', verbose: false })
    const secondPlugin = stackemic({ projectKey: 'demo', verbose: false })
    await (firstPlugin as any).config({}, { command: 'build', mode: 'production' })
    await (secondPlugin as any).config({}, { command: 'build', mode: 'production' })

    const first = await (firstPlugin as any).load('/@id/virtual:stackemic')
    const second = await (secondPlugin as any).load('/@id/virtual:stackemic')

    expect(cache.readJsonFile).toHaveBeenCalledTimes(2)
    expect(second).toBe(first)
    expect(first).not.toContain('generated_at')
    expect(first).not.toContain('first-cache')
  })

  it('uses the exact strict artifact export target without identity heuristics', async () => {
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/collision',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...clientsCacheMock(() =>
        createStrictArtifacts({
          endpoints: {
            'Experiments.list': {
              id: 'Experiments.list',
              method: 'GET',
              path: '/api/experiments',
              summary: null,
              description: null,
              tags: [],
              path_params: [],
              query_params: [],
              request_required: false,
              request_schema: null,
              response_schema: null,
              success_status: '200',
              options: {},
              error_contract: {},
              related_methods: [],
            },
          },
          stacks: {
            'pkg:ExperimentRecord': {
              export_name: 'ExperimentsStack',
              model_name: 'ExperimentRecord',
              module: 'pkg',
              methods: {},
            },
            'pkg:ExperimentsStack': {
              export_name: 'ExperimentsstackStack',
              model_name: 'ExperimentsStack',
              module: 'pkg',
              methods: {
                list_experiments: {
                  endpoint_id: 'Experiments.list',
                  http_method: 'GET',
                  path: '/api/experiments',
                  path_params: [],
                  query_params: [],
                  has_body: false,
                },
              },
            },
          },
          exports: {
            ExperimentsStack: 'pkg:ExperimentRecord',
            ExperimentsstackStack: 'pkg:ExperimentsStack',
          },
          models: {
            'pkg:ExperimentRecord': { name: 'ExperimentRecord', module: 'pkg' },
            'pkg:ExperimentsStack': { name: 'ExperimentsStack', module: 'pkg' },
          },
        })
      ),
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo' })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })
    const content = await (plugin as any).load('/@id/virtual:stackemic')

    expect(content).toContain('export const ExperimentsStack = stackemic.stacks["pkg:ExperimentRecord"]')
    expect(content).not.toContain('export const ExperimentsStack = stackemic.stacks["pkg:ExperimentsStack"]')
  })

  it('fails fast on malformed cached artifacts payloads', async () => {
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/project',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...clientsCacheMock(() => ({
        version: 3,
        generated_at: new Date().toISOString(),
        application: { id: 'test-app', root: '/tmp/test-app' },
        applications: {},
        base_url: '/api',
        stacks: {},
        exports: {},
        models: {},
        schemas: {},
      })),
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo', startupMaxWaitMs: 0 })

    await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).rejects.toThrow('Missing endpoints')
  })

  it('serve mode keeps waiting past the default timeout while cache artifacts boot', async () => {
    let attempts = 0
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => {
        attempts += 1
        if (attempts === 1) return []
        return [
          {
            directory: '/tmp/project',
            meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
          },
        ]
      }),
      ...clientsCacheMock(() => createStrictArtifacts()),
      getProjectsDirs: vi.fn(() => []),
    }))
    const dateNowSpy = vi
      .spyOn(Date, 'now')
      .mockImplementationOnce(() => 0)
      .mockImplementationOnce(() => 20_000)
      .mockImplementationOnce(() => 40_000)

    try {
      const { stackemic } = await import('../../src/plugins/vite.js')
      const plugin = stackemic({ projectKey: 'demo', retryDelayMs: 0 })

      await expect(
        (plugin as any).config({}, { command: 'serve', mode: 'development' })
      ).resolves.toMatchObject({ server: { proxy: { '^/api(?:/|\\?|$)': expect.any(Object) } } })
      expect(attempts).toBe(2)
    } finally {
      dateNowSpy.mockRestore()
    }
  })

  it('build mode fails after the timeout when cache artifacts never appear', async () => {
    vi.doMock('../../src/cache.js', () => ({
      listProjects: vi.fn(async () => []),
      loadArtifactJson: vi.fn(async () => null),
      getProjectsDirs: vi.fn(() => []),
      readJsonFile: vi.fn(async () => null),
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({
      projectKey: 'demo',
      startupMaxWaitMs: 0,
    })

    await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).rejects.toThrow(
      'Stackemic artifacts for projectKey "demo" were not found in the local cache. Start the backend with the same projectKey, and ensure frontend and backend share one STACKEMIC_CACHE_DIR root.'
    )
  })
})

function endpoint(id: string, path: string) {
  return {
    id,
    method: 'GET',
    path,
    summary: null,
    description: null,
    tags: [],
    path_params: [],
    query_params: [],
    request_required: false,
    request_schema: null,
    response_schema: null,
    response_transport: 'json',
    stream_item_schema: null,
    success_status: '200',
    options: {},
    error_contract: {},
    related_methods: [],
  }
}

const SERVE = { command: 'serve', mode: 'development' }
const API_CONTEXT = '^/api(?:/|\\?|$)'

function mockCachedArtifacts(artifacts: unknown) {
  vi.doMock('../../src/cache.js', () => ({
    listProjects: vi.fn(async () => [
      {
        directory: '/tmp/project',
        meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
      },
    ]),
    ...clientsCacheMock(() => artifacts),
  }))
}

function mockLiveRuntime(...origins: Array<string | null>) {
  const resolveLiveRuntimeOrigin = vi.fn(async () => (origins.length > 1 ? origins.shift() : origins[0]) ?? null)
  vi.doMock('../../src/runtime-origin.js', () => ({ resolveLiveRuntimeOrigin }))
  return resolveLiveRuntimeOrigin
}

function fakeResponse() {
  const headers: Record<string, string> = {}
  return {
    statusCode: 200,
    body: '',
    writableEnded: false,
    headers,
    setHeader(name: string, value: string) {
      headers[name.toLowerCase()] = value
    },
    end(body?: string) {
      this.body = body ?? ''
      this.writableEnded = true
    },
  }
}

describe('Vite Plugin - live runtime proxy', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.doUnmock('../../src/cache.js')
    vi.doUnmock('../../src/runtime-origin.js')
    vi.resetModules()
  })

  it('proxies the artifact route prefixes during serve without user proxy config', async () => {
    mockCachedArtifacts(createStrictArtifacts())
    const { stackemic } = await import('../../src/plugins/vite.js')

    const result = await (stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)

    expect(Object.keys(result.server.proxy)).toEqual([API_CONTEXT])
    expect(result.server.proxy[API_CONTEXT]).toMatchObject({ changeOrigin: true, ws: true })
    const context = new RegExp(API_CONTEXT)
    expect(context.test('/api')).toBe(true)
    expect(context.test('/api/users?done=false')).toBe(true)
    expect(context.test('/api?x=1')).toBe(true)
    expect(context.test('/apiary.js')).toBe(false)
    expect(context.test('/src/api/users.ts')).toBe(false)
  })

  it('adds no proxy for builds', async () => {
    mockCachedArtifacts(createStrictArtifacts())
    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo' }) as any

    await expect(plugin.config({}, { command: 'build', mode: 'production' })).resolves.toBeUndefined()
    await expect(plugin.load('/@id/virtual:stackemic')).resolves.toContain('export const Users')
  })

  it('derives one exact context per same-origin first path segment', async () => {
    mockCachedArtifacts(
      createStrictArtifacts({
        base_url: '',
        endpoints: {
          'Users.list': endpoint('Users.list', '/api/users'),
          'Users.one': endpoint('Users.one', '/api/users/{id}'),
          'Health.live': endpoint('Health.live', '/health.check/live'),
          'Item.get': endpoint('Item.get', '/{item}/detail'),
        },
        applications: {
          billing: {
            mode: 'preserve',
            mount_path: '/billing',
            project_key: 'billing',
            source_project_key: 'billing',
            artifacts: createStrictArtifacts({
              application: { id: 'billing', root: '/tmp/billing' },
              base_url: '/billing',
              endpoints: { 'Invoice.list': endpoint('Invoice.list', '/invoices') },
              stacks: {},
              exports: {},
              models: {},
            }),
          },
          merged: {
            mode: 'merge',
            mount_path: null,
            project_key: 'test-app',
            source_project_key: 'merged',
          },
        },
      })
    )
    const { stackemic } = await import('../../src/plugins/vite.js')

    const result = await (stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)

    expect(Object.keys(result.server.proxy).sort()).toEqual(
      [API_CONTEXT, '^/billing(?:/|\\?|$)', '^/health\\.check(?:/|\\?|$)'].sort()
    )
  })

  it.each(['https://api.example.com', '//api.example.com/v1'])(
    'adds no proxy when routes use the cross-origin base URL %s',
    async (baseUrl) => {
      mockCachedArtifacts(createStrictArtifacts({ base_url: baseUrl }))
      const { stackemic } = await import('../../src/plugins/vite.js')

      await expect((stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)).resolves.toBeUndefined()
    }
  )

  it('targets the live runtime origin resolved for each request', async () => {
    mockCachedArtifacts(createStrictArtifacts())
    const resolveLiveRuntimeOrigin = mockLiveRuntime('http://127.0.0.1:8123', 'http://127.0.0.1:9456')
    const { stackemic } = await import('../../src/plugins/vite.js')
    const result = await (stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)
    const proxyOptions = result.server.proxy[API_CONTEXT]
    proxyOptions.configure(new EventEmitter(), proxyOptions)
    const req = { url: '/api/users' }

    await expect(proxyOptions.bypass(req, fakeResponse(), { ...proxyOptions })).resolves.toBeUndefined()
    expect(proxyOptions.target).toBe('http://127.0.0.1:8123')
    await expect(proxyOptions.bypass(req, fakeResponse(), { ...proxyOptions })).resolves.toBeUndefined()
    expect(proxyOptions.target).toBe('http://127.0.0.1:9456')
    expect(resolveLiveRuntimeOrigin).toHaveBeenCalledWith('demo')
  })

  it('answers 503 with the startup contract when no runtime is live', async () => {
    mockCachedArtifacts(createStrictArtifacts())
    mockLiveRuntime(null)
    const { stackemic } = await import('../../src/plugins/vite.js')
    const result = await (stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)
    const proxyOptions = result.server.proxy[API_CONTEXT]
    proxyOptions.configure(new EventEmitter(), proxyOptions)
    const res = fakeResponse()

    const outcome = await proxyOptions.bypass({ url: '/api/users' }, res, { ...proxyOptions })

    expect(typeof outcome).toBe('string')
    expect(res.writableEnded).toBe(true)
    expect(res.statusCode).toBe(503)
    expect(res.headers['content-type']).toBe('application/json; charset=utf-8')
    expect(res.headers['retry-after']).toBe('1')
    expect(res.headers['cache-control']).toBe('no-store, max-age=0')
    expect(JSON.parse(res.body)).toEqual({
      detail: {
        code: 'runtime_not_ready',
        message:
          'No live Stackemic runtime for projectKey "demo". Start the backend in dev mode with the same projectKey, and ensure frontend and backend share one STACKEMIC_CACHE_DIR root.',
      },
    })
    expect(proxyOptions.target).toBeUndefined()
  })

  it('answers the startup contract when the registered runtime refuses the connection', async () => {
    mockCachedArtifacts(createStrictArtifacts())
    mockLiveRuntime('http://127.0.0.1:8123')
    const { stackemic } = await import('../../src/plugins/vite.js')
    const result = await (stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)
    const proxyOptions = result.server.proxy[API_CONTEXT]
    const proxy = new EventEmitter()
    proxyOptions.configure(proxy, proxyOptions)
    const res = { ...fakeResponse(), headersSent: false }

    proxy.emit('error', Object.assign(new Error('connect ECONNREFUSED'), { code: 'ECONNREFUSED' }), { url: '/api/users' }, res)

    expect(res.statusCode).toBe(503)
    expect(res.headers['retry-after']).toBe('1')
    expect(JSON.parse(res.body).detail.code).toBe('runtime_not_ready')
  })

  it('leaves other proxy errors and sent responses to Vite', async () => {
    mockCachedArtifacts(createStrictArtifacts())
    mockLiveRuntime('http://127.0.0.1:8123')
    const { stackemic } = await import('../../src/plugins/vite.js')
    const result = await (stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)
    const proxyOptions = result.server.proxy[API_CONTEXT]
    const proxy = new EventEmitter()
    proxyOptions.configure(proxy, proxyOptions)
    const other = { ...fakeResponse(), headersSent: false }
    const sent = { ...fakeResponse(), headersSent: true }

    proxy.emit('error', Object.assign(new Error('socket hang up'), { code: 'EPIPE' }), { url: '/api/users' }, other)
    proxy.emit('error', Object.assign(new Error('connect ECONNREFUSED'), { code: 'ECONNREFUSED' }), { url: '/api/users' }, sent)

    expect(other.writableEnded).toBe(false)
    expect(sent.writableEnded).toBe(false)
  })

  it('rejects WebSocket upgrades when no runtime is live', async () => {
    mockCachedArtifacts(createStrictArtifacts())
    mockLiveRuntime(null)
    const { stackemic } = await import('../../src/plugins/vite.js')
    const result = await (stackemic({ projectKey: 'demo' }) as any).config({}, SERVE)
    const proxyOptions = result.server.proxy[API_CONTEXT]
    proxyOptions.configure(new EventEmitter(), proxyOptions)

    await expect(proxyOptions.bypass({ url: '/api/stream' }, undefined, { ...proxyOptions })).resolves.toBe(false)
  })
})
