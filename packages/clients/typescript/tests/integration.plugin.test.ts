import { afterEach, describe, expect, it, vi } from 'vitest'
import { clientsCacheMock } from './helpers/clients-cache-mock.js'

function strictArtifact() {
  return {
    version: 3,
    generated_at: new Date().toISOString(),
    application: { id: 'test-app', root: '/tmp/test-app' },
    applications: {},
    base_url: '/api',
    endpoints: {
      'TestStack.get': {
        id: 'TestStack.get',
        method: 'GET',
        path: '/api/test',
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
      'test:TestStack': {
        export_name: 'TestStack',
        model_name: 'TestStack',
        module: 'test',
        primary_model_id: 'test:TestStack',
        model_ids: ['test:TestStack'],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: ['TestStack.get'],
        methods: {
          get: {
            endpoint_id: 'TestStack.get',
            http_method: 'GET',
            path: '/api/test',
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: { TestStack: 'test:TestStack' },
    models: { 'test:TestStack': { name: 'TestStack', module: 'test' } },
    schemas: {},
  }
}

describe('Vite Plugin Integration Tests (project-key cache mode)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.doUnmock('../src/cache.js')
    vi.resetModules()
  })

  it('resolves module IDs correctly', async () => {
    vi.doMock('../src/cache.js', () => ({
      listProjects: vi.fn(async () => []),
      loadArtifactJson: vi.fn(async () => null),
      getProjectsDirs: vi.fn(() => []),
      readJsonFile: vi.fn(async () => null),
    }))
    const { stackemic } = await import('../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo' })

    expect(plugin.resolveId!('virtual:stackemic')).toBe('/@id/virtual:stackemic')
    expect(plugin.resolveId!('stackemic')).toBe('/@id/virtual:stackemic')
    expect(plugin.resolveId!('other-module')).toBeNull()
  })

  it('loads strict cached payloads across config, buildStart, and load', async () => {
    vi.doMock('../src/cache.js', () => ({
      listProjects: vi.fn(async () => [
        {
          directory: '/tmp/test',
          meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
        },
      ]),
      ...clientsCacheMock(() => strictArtifact()),
    }))
    const { stackemic } = await import('../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo' })

    expect(plugin.name).toBe('stackemic:virtual')
    expect(plugin.enforce).toBe('pre')
    await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).resolves.toBeUndefined()
    await expect((plugin as any).buildStart()).resolves.toBeUndefined()
    await expect((plugin as any).load('/@id/virtual:stackemic')).resolves.toContain('createStackemicClient')
  })

  it('fails when the cache never produces the requested project key', async () => {
    vi.doMock('../src/cache.js', () => ({
      listProjects: vi.fn(async () => []),
      loadArtifactJson: vi.fn(async () => null),
      getProjectsDirs: vi.fn(() => []),
      readJsonFile: vi.fn(async () => null),
    }))
    const { stackemic } = await import('../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'missing', startupMaxWaitMs: 0 })

    await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).rejects.toThrow(
      'Stackemic artifacts for projectKey "missing" were not found in the local cache.'
    )
  })
})
