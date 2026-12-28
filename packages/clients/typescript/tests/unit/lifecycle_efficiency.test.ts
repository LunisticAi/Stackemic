import { afterEach, describe, expect, it, vi } from 'vitest'

describe('Vite Plugin Lifecycle Efficiency', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.doUnmock('../../src/cache.js')
    vi.resetModules()
  })

  it('does not reread cached artifacts on repeated load after config', async () => {
    const listProjects = vi.fn(async () => [
      {
        directory: '/tmp/project',
        meta: { project_key: 'demo', updated_at: '2026-04-15T10:00:00Z', artifacts: {} },
      },
    ])
    const loadArtifactJson = vi.fn(async () => ({
      default: 'default',
      clients: { default: 'clients/default.json' },
    }))
    const readJsonFile = vi.fn(async () => ({
      version: 3,
      generated_at: new Date().toISOString(),
      application: { id: 'test-app', root: '/tmp/test-app' },
      applications: {},
      base_url: '/api',
      endpoints: {},
      stacks: {},
      exports: {},
      models: {},
      schemas: {},
    }))
    vi.doMock('../../src/cache.js', () => ({
      listProjects,
      loadArtifactJson,
      readJsonFile,
    }))

    const { stackemic } = await import('../../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo' })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })
    expect(loadArtifactJson).toHaveBeenCalledTimes(1)
    expect(readJsonFile).toHaveBeenCalledTimes(1)

    await (plugin as any).load('/@id/virtual:stackemic')
    await (plugin as any).load('/@id/virtual:stackemic')

    expect(listProjects).toHaveBeenCalledTimes(1)
    expect(loadArtifactJson).toHaveBeenCalledTimes(1)
    expect(readJsonFile).toHaveBeenCalledTimes(1)
  })
})
