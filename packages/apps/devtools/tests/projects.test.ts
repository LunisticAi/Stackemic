import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import http from 'node:http'
import path from 'node:path'
import fs from 'node:fs/promises'

import { getDemoArtifact } from '../src/mockArtifacts'
import { createDevtoolsServer } from '../src/server/server'

let discoverLiveProjects: ((options?: { force?: boolean }) => Promise<unknown[]>) | null = null
let resolveLiveProject:
  | ((instanceId: string, options?: { projectKey?: string | null }) => Promise<unknown>)
  | null = null
let clearProjectsDiscoveryCache: (() => void) | null = null
let cacheRoot = ''
let registryRoot = ''
let previousCacheOverride: string | undefined
let previousRegistryOverride: string | undefined

function registrationFile(instanceId: string): string {
  return path.join(registryRoot, `${instanceId}.json`)
}

const APP_ROOT = process.cwd().endsWith(`${path.sep}apps${path.sep}devtools`)
  ? process.cwd()
  : path.resolve(process.cwd(), 'packages/apps/devtools')

type RuntimePayload = {
  version: number
  instance_id: string
  project_key: string
  app_name: string
  project_root: string
  origin: string
  pid: number
  last_seen_at: string
  artifacts_etag?: string
  artifacts_updated_at?: string
}

async function writeRegistration(payload: RuntimePayload) {
  await fs.mkdir(registryRoot, { recursive: true })
  const recordPath = registrationFile(payload.instance_id)
  await fs.writeFile(recordPath, JSON.stringify(payload, null, 2), 'utf8')
}

async function requestPrune(method: string): Promise<number> {
  const server = createDevtoolsServer({ staticRoot: cacheRoot })
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
  const port = (server.address() as { port: number }).port
  try {
    return await new Promise<number>((resolve, reject) => {
      const request = http.request(
        {
          host: '127.0.0.1',
          port,
          method,
          path: '/stackemic/registrations/prune',
          headers: { Host: `127.0.0.1:${port}` },
        },
        (response) => {
          response.resume()
          response.on('end', () => resolve(response.statusCode ?? 0))
        },
      )
      request.on('error', reject)
      request.end()
    })
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()))
  }
}

async function postPrune(): Promise<{ status: number }> {
  return { status: await requestPrune('POST') }
}

function mockRuntimeProbe(
  byOrigin: Record<string, { instance_id: string; project_key: string } | 'unreachable'>,
) {
  const fallbackQueue = Object.values(byOrigin)
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: unknown) => {
      const raw =
        typeof input === 'string'
          ? input
          : input instanceof URL
            ? input.toString()
            : typeof (input as { url?: unknown })?.url === 'string'
              ? String((input as { url: string }).url)
              : String(input)
      let entry: { instance_id: string; project_key: string } | 'unreachable' | undefined
      try {
        const url = new URL(raw)
        const origin = `${url.protocol}//${url.host}`
        entry = byOrigin[origin]
      } catch {
        entry = fallbackQueue.shift()
      }
      if (!entry || entry === 'unreachable') {
        throw new Error('network failure')
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            instance_id: entry.instance_id,
            project_key: entry.project_key,
          }
        },
      } as Response
    }),
  )
}

describe('/stackemic/projects live runtime catalog', () => {
  beforeAll(async () => {
    previousCacheOverride = process.env.STACKEMIC_CACHE_DIR
    previousRegistryOverride = process.env.STACKEMIC_RUNTIME_REGISTRY_DIR
    cacheRoot = await fs.mkdtemp(path.join(process.cwd(), '.tmp-devtools-projects-'))
    registryRoot = path.join(cacheRoot, 'runtime-registry')
    process.env.STACKEMIC_CACHE_DIR = cacheRoot
    process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = registryRoot

    const catalog = await import('../runtimeCatalog')
    discoverLiveProjects = catalog.discoverLiveProjects
    resolveLiveProject = catalog.resolveLiveProject
    clearProjectsDiscoveryCache = catalog.clearProjectsDiscoveryCache
  }, 30000)

  beforeEach(async () => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.spyOn(process, 'kill').mockImplementation(() => true)
    clearProjectsDiscoveryCache?.()
    await fs.rm(path.join(cacheRoot, 'projects'), { recursive: true, force: true })
    await fs.rm(registryRoot, { recursive: true, force: true })
  })

  afterAll(async () => {
    if (previousCacheOverride === undefined) {
      delete process.env.STACKEMIC_CACHE_DIR
    } else {
      process.env.STACKEMIC_CACHE_DIR = previousCacheOverride
    }
    if (previousRegistryOverride === undefined) {
      delete process.env.STACKEMIC_RUNTIME_REGISTRY_DIR
    } else {
      process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = previousRegistryOverride
    }
    if (cacheRoot) {
      await fs.rm(cacheRoot, { recursive: true, force: true })
    }
  }, 30000)

  it('reuses canonical typescript cache helpers', async () => {
    const source = await fs.readFile(path.resolve(APP_ROOT, 'runtimeCatalog.ts'), 'utf8')
    expect(source).toContain("from '@lunisticai/stackemic/node'")
    expect(source).toContain('listRuntimeRegistrations')
    expect(source).not.toContain("'runtimes'")
    expect(source).not.toContain("from '../../clients/typescript/src/cache'")
  })

  it('lists a live runtime whose project keeps its artifacts in another cache directory', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'own-cache:4343',
      project_key: 'own-cache',
      app_name: 'own-cache',
      project_root: '/tmp/workspaces/own-cache',
      origin: 'http://127.0.0.1:8043',
      pid: 4343,
      last_seen_at: '2026-04-02T11:00:00Z',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8043': { instance_id: 'own-cache:4343', project_key: 'own-cache' },
    })

    const projects = (await discoverLiveProjects!({ force: true })) as Array<{ instance_id: string }>

    expect(projects.map((entry) => entry.instance_id)).toEqual(['own-cache:4343'])
    await expect(fs.access(path.join(cacheRoot, 'projects', 'own-cache'))).rejects.toMatchObject({
      code: 'ENOENT',
    })
  })

  it('reads live registrations from cache and surfaces artifact signals', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'app-1234:4242',
      project_key: 'app-1234',
      app_name: 'primary',
      project_root: '/tmp/workspaces/primary-workspace',
      origin: 'http://127.0.0.1:8010',
      pid: 4242,
      last_seen_at: '2026-04-02T11:00:00Z',
      artifacts_etag: 'artifact-etag-1',
      artifacts_updated_at: '2026-04-02T11:00:00Z',
    })

    mockRuntimeProbe({
      'http://127.0.0.1:8010': { instance_id: 'app-1234:4242', project_key: 'app-1234' },
    })

    const projects = (await discoverLiveProjects!()) as Array<{
      instance_id: string
      project_key: string
      display_name: string
      last_seen_at: string
      artifacts_etag: string | null
      artifacts_updated_at: string | null
      project_root?: string
    }>

    expect(projects).toHaveLength(1)
    expect(projects[0].instance_id).toBe('app-1234:4242')
    expect(projects[0].project_key).toBe('app-1234')
    expect(projects[0].display_name).toBe('primary-workspace')
    expect(projects[0].last_seen_at).toBe('2026-04-02T11:00:00Z')
    expect(projects[0].artifacts_etag).toBe('artifact-etag-1')
    expect(projects[0].artifacts_updated_at).toBe('2026-04-02T11:00:00Z')
    expect(projects[0].project_root).toBeUndefined()
  })

  it('drops malformed registrations and non-loopback origins', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'good-app:1111',
      project_key: 'good-app',
      app_name: 'good',
      project_root: '/tmp/workspaces/good',
      origin: 'http://127.0.0.1:8020',
      pid: 1111,
      last_seen_at: '2026-04-02T11:10:00Z',
    })
    await writeRegistration({
      version: 1,
      instance_id: 'bad-origin:2222',
      project_key: 'bad-origin',
      app_name: 'bad',
      project_root: '/tmp/workspaces/bad',
      origin: 'http://10.0.0.1:9000',
      pid: 2222,
      last_seen_at: '2026-04-02T11:11:00Z',
    })
    await fs.writeFile(registrationFile('bad-shape:3333'), '{"oops":true}', 'utf8')
    mockRuntimeProbe({
      'http://127.0.0.1:8020': { instance_id: 'good-app:1111', project_key: 'good-app' },
    })

    const projects = (await discoverLiveProjects!()) as Array<{ instance_id: string }>
    expect(projects.map((entry) => entry.instance_id)).toEqual(['good-app:1111'])

    await expect(
      fs.access(registrationFile('bad-origin:2222')),
    ).resolves.toBeUndefined()
    await expect(
      fs.access(registrationFile('bad-shape:3333')),
    ).resolves.toBeUndefined()

    await postPrune()
    await expect(
      fs.access(registrationFile('bad-origin:2222')),
    ).rejects.toMatchObject({ code: 'ENOENT' })
    await expect(
      fs.access(registrationFile('bad-shape:3333')),
    ).rejects.toMatchObject({ code: 'ENOENT' })
  })

  it('deduplicates repeated project keys by latest last_seen_at', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'dup-app:5555',
      project_key: 'dup-app',
      app_name: 'dup-old',
      project_root: '/tmp/workspaces/dup-old',
      origin: 'http://127.0.0.1:8050',
      pid: 5555,
      last_seen_at: '2026-04-02T11:00:00Z',
      artifacts_etag: 'etag-old',
    })
    await writeRegistration({
      version: 1,
      instance_id: 'dup-app:7777',
      project_key: 'dup-app',
      app_name: 'dup-new',
      project_root: '/tmp/workspaces/dup-new',
      origin: 'http://127.0.0.1:8051',
      pid: 7777,
      last_seen_at: '2026-04-02T11:30:00Z',
      artifacts_etag: 'etag-new',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8050': { instance_id: 'dup-app:5555', project_key: 'dup-app' },
      'http://127.0.0.1:8051': { instance_id: 'dup-app:7777', project_key: 'dup-app' },
    })

    const projects = (await discoverLiveProjects!({ force: true })) as Array<{
      instance_id: string
      project_key: string
      artifacts_etag: string | null
    }>
    expect(projects).toHaveLength(1)
    expect(projects[0].instance_id).toBe('dup-app:7777')
    expect(projects[0].project_key).toBe('dup-app')
    expect(projects[0].artifacts_etag).toBe('etag-new')
  })

  it('prunes dead local runtime pid registrations without probing them', async () => {
    const killMock = vi.spyOn(process, 'kill').mockImplementation((pid: number | string) => {
      if (Number(pid) === 5555) {
        const error = new Error('dead process') as NodeJS.ErrnoException
        error.code = 'ESRCH'
        throw error
      }
      return true
    })
    await writeRegistration({
      version: 1,
      instance_id: 'stale-app:5555',
      project_key: 'stale-app',
      app_name: 'stale',
      project_root: '/tmp/workspaces/stale',
      origin: 'http://127.0.0.1:8055',
      pid: 5555,
      last_seen_at: '2026-04-02T11:00:00Z',
    })
    await writeRegistration({
      version: 1,
      instance_id: 'fresh-app:7777',
      project_key: 'fresh-app',
      app_name: 'fresh',
      project_root: '/tmp/workspaces/fresh',
      origin: 'http://127.0.0.1:8077',
      pid: 7777,
      last_seen_at: '2026-04-02T11:30:00Z',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8077': { instance_id: 'fresh-app:7777', project_key: 'fresh-app' },
    })
    const fetchMock = vi.mocked(fetch)

    const projects = (await discoverLiveProjects!({ force: true })) as Array<{ instance_id: string }>

    expect(projects.map((entry) => entry.instance_id)).toEqual(['fresh-app:7777'])
    expect(killMock).toHaveBeenCalledWith(5555, 0)
    expect(killMock).toHaveBeenCalledWith(7777, 0)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0] as string).toBe('http://127.0.0.1:8077/_stackemic/runtime?probe=1')
    await expect(
      fs.access(registrationFile('stale-app:5555')),
    ).resolves.toBeUndefined()

    const pruned = await postPrune()
    expect(pruned.status).toBe(200)
    await expect(
      fs.access(registrationFile('stale-app:5555')),
    ).rejects.toMatchObject({ code: 'ENOENT' })
  })

  it('resolveLiveProject force-refreshes when cached catalog misses new registration', async () => {
    mockRuntimeProbe({})
    const initial = await resolveLiveProject!('later-app:9999')
    expect(initial).toBeNull()

    await writeRegistration({
      version: 1,
      instance_id: 'later-app:9999',
      project_key: 'later-app',
      app_name: 'later',
      project_root: '/tmp/workspaces/later',
      origin: 'http://127.0.0.1:8099',
      pid: 9999,
      last_seen_at: '2026-04-02T11:59:00Z',
      artifacts_etag: 'etag-later',
      artifacts_updated_at: '2026-04-02T11:59:00Z',
    })

    mockRuntimeProbe({
      'http://127.0.0.1:8099': { instance_id: 'later-app:9999', project_key: 'later-app' },
    })

    const resolved = (await resolveLiveProject!('later-app:9999')) as { instance_id: string } | null
    expect(resolved?.instance_id).toBe('later-app:9999')
  })

  it('resolveLiveProject falls forward to the latest runtime for a stale instance in the same project', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'restart-app:2222',
      project_key: 'restart-app',
      app_name: 'restart',
      project_root: '/tmp/workspaces/restart',
      origin: 'http://127.0.0.1:8022',
      pid: 2222,
      last_seen_at: '2026-04-02T12:01:00Z',
      artifacts_etag: 'etag-restart',
      artifacts_updated_at: '2026-04-02T12:01:00Z',
    })

    mockRuntimeProbe({
      'http://127.0.0.1:8022': { instance_id: 'restart-app:2222', project_key: 'restart-app' },
    })

    const resolved = (await resolveLiveProject!('restart-app:1111', {
      projectKey: 'restart-app',
    })) as { instance_id: string; project_key: string } | null

    expect(resolved?.instance_id).toBe('restart-app:2222')
    expect(resolved?.project_key).toBe('restart-app')
  })

  it('retains reachable runtime registrations', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'reachable:4444',
      project_key: 'reachable',
      app_name: 'reachable',
      project_root: '/tmp/workspaces/reachable',
      origin: 'http://127.0.0.1:8044',
      pid: 4444,
      last_seen_at: '2026-04-02T12:00:00Z',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8044': { instance_id: 'reachable:4444', project_key: 'reachable' },
    })
    const projects = (await discoverLiveProjects!({ force: true })) as Array<{ instance_id: string }>
    expect(projects.map((item) => item.instance_id)).toEqual(['reachable:4444'])
  })

  it('probes each candidate in probe mode during discovery and again on resolve', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'probe-mode:4747',
      project_key: 'probe-mode',
      app_name: 'probe-mode',
      project_root: '/tmp/workspaces/probe-mode',
      origin: 'http://127.0.0.1:8047',
      pid: 4747,
      last_seen_at: '2026-04-02T12:12:00Z',
    })

    const fetchMock = vi.fn(async (input: unknown) => {
      const raw =
        typeof input === 'string'
          ? input
          : input instanceof URL
            ? input.toString()
            : typeof (input as { url?: unknown })?.url === 'string'
              ? String((input as { url: string }).url)
              : String(input)
      const url = new URL(raw)
      expect(url.pathname).toBe('/_stackemic/runtime')
      expect(url.searchParams.get('probe')).toBe('1')
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            instance_id: 'probe-mode:4747',
            project_key: 'probe-mode',
          }
        },
      } as Response
    })
    vi.stubGlobal('fetch', fetchMock)

    const projects = (await discoverLiveProjects!({ force: true })) as Array<{ instance_id: string }>
    expect(projects.map((item) => item.instance_id)).toEqual(['probe-mode:4747'])
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const resolved = (await resolveLiveProject!('probe-mode:4747')) as { instance_id: string } | null
    expect(resolved?.instance_id).toBe('probe-mode:4747')
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('hides unreachable runtimes from discovery without deleting their registrations', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'served:6100',
      project_key: 'served',
      app_name: 'served',
      project_root: '/tmp/workspaces/served',
      origin: 'http://127.0.0.1:8061',
      pid: 6100,
      last_seen_at: '2026-04-02T12:00:00Z',
    })
    await writeRegistration({
      version: 1,
      instance_id: 'unbound:6200',
      project_key: 'unbound',
      app_name: 'unbound',
      project_root: '/tmp/workspaces/unbound',
      origin: 'http://127.0.0.1:8062',
      pid: 6200,
      last_seen_at: '2026-04-02T12:30:00Z',
    })
    await writeRegistration({
      version: 1,
      instance_id: 'impostor:6300',
      project_key: 'impostor',
      app_name: 'impostor',
      project_root: '/tmp/workspaces/impostor',
      origin: 'http://127.0.0.1:8063',
      pid: 6300,
      last_seen_at: '2026-04-02T12:45:00Z',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8061': { instance_id: 'served:6100', project_key: 'served' },
      'http://127.0.0.1:8062': 'unreachable',
      'http://127.0.0.1:8063': { instance_id: 'other:1', project_key: 'other' },
    })

    const projects = (await discoverLiveProjects!({ force: true })) as Array<{ instance_id: string }>

    expect(projects.map((item) => item.instance_id)).toEqual(['served:6100'])
    await expect(
      fs.access(registrationFile('unbound:6200')),
    ).resolves.toBeUndefined()
    await expect(
      fs.access(registrationFile('impostor:6300')),
    ).resolves.toBeUndefined()
  })

  it('lists an older reachable runtime of a project when the latest one is unreachable', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'restarted:7100',
      project_key: 'restarted',
      app_name: 'restarted',
      project_root: '/tmp/workspaces/restarted',
      origin: 'http://127.0.0.1:8071',
      pid: 7100,
      last_seen_at: '2026-04-02T12:00:00Z',
    })
    await writeRegistration({
      version: 1,
      instance_id: 'restarted:7200',
      project_key: 'restarted',
      app_name: 'restarted',
      project_root: '/tmp/workspaces/restarted',
      origin: 'http://127.0.0.1:8072',
      pid: 7200,
      last_seen_at: '2026-04-02T12:30:00Z',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8071': { instance_id: 'restarted:7100', project_key: 'restarted' },
      'http://127.0.0.1:8072': 'unreachable',
    })

    const projects = (await discoverLiveProjects!({ force: true })) as Array<{ instance_id: string }>

    expect(projects.map((item) => item.instance_id)).toEqual(['restarted:7100'])
  })

  it('deletes the registration of a listed runtime that stops answering when it is resolved', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'offline:4545',
      project_key: 'offline',
      app_name: 'offline',
      project_root: '/tmp/workspaces/offline',
      origin: 'http://127.0.0.1:8045',
      pid: 4545,
      last_seen_at: '2026-04-02T12:05:00Z',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8045': { instance_id: 'offline:4545', project_key: 'offline' },
    })
    expect(((await discoverLiveProjects!()) as Array<{ instance_id: string }>).map((item) => item.instance_id))
      .toEqual(['offline:4545'])
    mockRuntimeProbe({
      'http://127.0.0.1:8045': 'unreachable',
    })
    const resolved = await resolveLiveProject!('offline:4545')
    expect(resolved).toBeNull()
    await expect(
      fs.access(registrationFile('offline:4545')),
    ).resolves.toBeUndefined()

    await postPrune()
    await expect(
      fs.access(registrationFile('offline:4545')),
    ).rejects.toMatchObject({ code: 'ENOENT' })
  })

  it('deletes the registration of a listed runtime whose identity changes when it is resolved', async () => {
    await writeRegistration({
      version: 1,
      instance_id: 'mismatch:4646',
      project_key: 'mismatch',
      app_name: 'mismatch',
      project_root: '/tmp/workspaces/mismatch',
      origin: 'http://127.0.0.1:8046',
      pid: 4646,
      last_seen_at: '2026-04-02T12:10:00Z',
    })
    mockRuntimeProbe({
      'http://127.0.0.1:8046': { instance_id: 'mismatch:4646', project_key: 'mismatch' },
    })
    expect(((await discoverLiveProjects!()) as Array<{ instance_id: string }>).map((item) => item.instance_id))
      .toEqual(['mismatch:4646'])
    mockRuntimeProbe({
      'http://127.0.0.1:8046': { instance_id: 'other:9999', project_key: 'other-project' },
    })
    const resolved = await resolveLiveProject!('mismatch:4646')
    expect(resolved).toBeNull()
    await expect(
      fs.access(registrationFile('mismatch:4646')),
    ).resolves.toBeUndefined()

    await postPrune()
    await expect(
      fs.access(registrationFile('mismatch:4646')),
    ).rejects.toMatchObject({ code: 'ENOENT' })
  })

  it('answers 405 to any method other than POST on the prune route', async () => {
    mockRuntimeProbe({})
    const status = await requestPrune('GET')
    expect(status).toBe(405)
  })
})

describe('/stackemic/projects cached project catalog', () => {
  let discoverProjects: (() => Promise<unknown[]>) | null = null
  let discoverCachedProjects: (() => Promise<unknown[]>) | null = null
  let resolveCachedProject: ((instanceId: string) => Promise<unknown>) | null = null
  let clearCache: (() => void) | null = null
  let localCacheRoot = ''
  let localPreviousOverride: string | undefined
  let localPreviousRegistryOverride: string | undefined

  type CachedProjectShape = {
    source: string
    instance_id: string
    project_key: string
    app_name: string
    display_name: string
    last_seen_at: string
    artifacts_etag: string | null
    artifacts_updated_at: string | null
    view_path?: string
  }

  async function writeCachedProject(options: {
    projectKey: string
    projectRoot: string
    generatedAt?: string
    updatedAt?: string
    view?: unknown
    directoryName?: string
    withMeta?: boolean
  }) {
    const dir = path.join(localCacheRoot, 'projects', options.directoryName ?? options.projectKey)
    await fs.mkdir(dir, { recursive: true })
    const viewPath = path.join(dir, 'devtools_view.json')
    const view =
      options.view === undefined
        ? { ...getDemoArtifact('exhaustive'), generated_at: options.generatedAt ?? '2026-10-01T10:00:00+00:00' }
        : options.view
    await fs.writeFile(viewPath, typeof view === 'string' ? view : JSON.stringify(view), 'utf8')
    if (options.withMeta !== false) {
      await fs.writeFile(
        path.join(dir, 'meta.json'),
        JSON.stringify({
          artifacts: {
            devtools_view: {
              path: viewPath,
              type: 'json',
              written_at: options.generatedAt ?? '2026-10-01T10:00:00+00:00',
            },
          },
          project_key: options.projectKey,
          project_root: options.projectRoot,
          source: 'runtime',
          updated_at: options.updatedAt ?? '2026-10-01T10:00:00+00:00',
        }),
        'utf8',
      )
    }
    return viewPath
  }

  beforeAll(async () => {
    localPreviousOverride = process.env.STACKEMIC_CACHE_DIR
    localPreviousRegistryOverride = process.env.STACKEMIC_RUNTIME_REGISTRY_DIR
    localCacheRoot = await fs.mkdtemp(path.join(process.cwd(), '.tmp-devtools-cached-projects-'))
    process.env.STACKEMIC_CACHE_DIR = localCacheRoot
    process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = path.join(localCacheRoot, 'runtime-registry')
    const catalog = await import('../runtimeCatalog')
    discoverProjects = catalog.discoverProjects
    discoverCachedProjects = catalog.discoverCachedProjects
    resolveCachedProject = catalog.resolveCachedProject
    clearCache = catalog.clearProjectsDiscoveryCache
  }, 30000)

  beforeEach(async () => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.spyOn(process, 'kill').mockImplementation(() => true)
    clearCache?.()
    await fs.rm(path.join(localCacheRoot, 'projects'), { recursive: true, force: true })
    await fs.rm(path.join(localCacheRoot, 'runtime-registry'), { recursive: true, force: true })
  })

  afterAll(async () => {
    if (localPreviousOverride === undefined) {
      delete process.env.STACKEMIC_CACHE_DIR
    } else {
      process.env.STACKEMIC_CACHE_DIR = localPreviousOverride
    }
    if (localPreviousRegistryOverride === undefined) {
      delete process.env.STACKEMIC_RUNTIME_REGISTRY_DIR
    } else {
      process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = localPreviousRegistryOverride
    }
    if (localCacheRoot) await fs.rm(localCacheRoot, { recursive: true, force: true })
  }, 30000)

  it('lists cached projects whose devtools_view.json is valid and whose project root exists', async () => {
    const projectRoot = path.join(localCacheRoot, 'workspaces', 'offline-workspace')
    await fs.mkdir(projectRoot, { recursive: true })
    const viewPath = await writeCachedProject({
      projectKey: 'offline-app',
      projectRoot,
      generatedAt: '2026-10-02T14:51:56.858614+00:00',
    })

    const projects = (await discoverCachedProjects!()) as CachedProjectShape[]
    expect(projects).toHaveLength(1)
    expect(projects[0]).toMatchObject({
      source: 'cache',
      instance_id: 'cache:offline-app',
      project_key: 'offline-app',
      app_name: 'offline-app',
      display_name: 'offline-workspace',
      last_seen_at: '2026-10-02T14:51:56.858614+00:00',
      artifacts_updated_at: '2026-10-02T14:51:56.858614+00:00',
    })
    expect(projects[0].artifacts_etag).toMatch(/^".+"$/)
    expect(projects[0].view_path).toBe(viewPath)
  })

  it('omits cached projects without a readable project root, meta, view artifact, or view file', async () => {
    const existingRoot = path.join(localCacheRoot, 'workspaces', 'kept')
    await fs.mkdir(existingRoot, { recursive: true })
    await writeCachedProject({ projectKey: 'kept', projectRoot: existingRoot })
    await writeCachedProject({
      projectKey: 'missing-root',
      projectRoot: path.join(localCacheRoot, 'workspaces', 'gone'),
    })
    await writeCachedProject({ projectKey: 'no-meta', projectRoot: existingRoot, withMeta: false })
    await fs.mkdir(path.join(localCacheRoot, 'projects', 'no-view'), { recursive: true })
    await fs.writeFile(
      path.join(localCacheRoot, 'projects', 'no-view', 'meta.json'),
      JSON.stringify({ artifacts: {}, project_key: 'no-view', project_root: existingRoot }),
      'utf8',
    )
    const deletedViewPath = await writeCachedProject({ projectKey: 'deleted-view', projectRoot: existingRoot })
    await fs.rm(deletedViewPath)

    const projects = (await discoverCachedProjects!()) as CachedProjectShape[]
    expect(projects.map((project) => project.project_key)).toEqual(['kept'])
  })

  it('lists cached projects from metadata and file stats without parsing the view', async () => {
    const root = path.join(localCacheRoot, 'workspaces', 'unparsed')
    await fs.mkdir(root, { recursive: true })
    const viewPath = await writeCachedProject({
      projectKey: 'unparsed',
      projectRoot: root,
      generatedAt: '2026-10-03T00:00:00+00:00',
      view: '{not json',
    })
    const readFile = vi.spyOn(fs, 'readFile')

    const projects = (await discoverCachedProjects!()) as CachedProjectShape[]
    expect(projects.map((project) => project.project_key)).toEqual(['unparsed'])
    expect(projects[0].last_seen_at).toBe('2026-10-03T00:00:00+00:00')
    expect(projects[0].artifacts_etag).toMatch(/^".+"$/)
    expect(readFile.mock.calls.some((call) => call[0] === viewPath)).toBe(false)
  })

  it('orders cached projects by generated_at descending and keeps one entry per project key', async () => {
    const olderRoot = path.join(localCacheRoot, 'workspaces', 'ordered-older')
    const newerRoot = path.join(localCacheRoot, 'workspaces', 'ordered-newer')
    await fs.mkdir(olderRoot, { recursive: true })
    await fs.mkdir(newerRoot, { recursive: true })
    await writeCachedProject({ projectKey: 'older', projectRoot: olderRoot, generatedAt: '2026-09-01T00:00:00+00:00' })
    await writeCachedProject({ projectKey: 'newer', projectRoot: newerRoot, generatedAt: '2026-10-01T00:00:00+00:00' })
    await writeCachedProject({
      projectKey: 'newer',
      projectRoot: newerRoot,
      generatedAt: '2026-08-01T00:00:00+00:00',
      updatedAt: '2026-08-01T00:00:00+00:00',
      directoryName: 'newer-stale-copy',
    })

    const projects = (await discoverCachedProjects!()) as CachedProjectShape[]
    expect(projects.map((project) => [project.project_key, project.last_seen_at])).toEqual([
      ['newer', '2026-10-01T00:00:00+00:00'],
      ['older', '2026-09-01T00:00:00+00:00'],
    ])
  })

  it('keeps one cached entry per project root and prefers the newest written_at', async () => {
    const root = path.join(localCacheRoot, 'workspaces', 'shared-root')
    await fs.mkdir(root, { recursive: true })
    await writeCachedProject({ projectKey: 'app-test-aaaa', projectRoot: root, generatedAt: '2026-09-01T00:00:00+00:00' })
    await writeCachedProject({ projectKey: 'app', projectRoot: root, generatedAt: '2026-10-01T00:00:00+00:00' })
    await writeCachedProject({ projectKey: 'app-test-bbbb', projectRoot: root, generatedAt: '2026-09-15T00:00:00+00:00' })
    await writeCachedProject({ projectKey: 'app-test-cccc', projectRoot: `${root}${path.sep}`, generatedAt: '2026-09-20T00:00:00+00:00' })
    const otherRoot = path.join(localCacheRoot, 'workspaces', 'other-root')
    await fs.mkdir(otherRoot, { recursive: true })
    await writeCachedProject({ projectKey: 'other', projectRoot: otherRoot, generatedAt: '2026-08-01T00:00:00+00:00' })

    const projects = (await discoverCachedProjects!()) as CachedProjectShape[]
    expect(projects.map((project) => project.project_key)).toEqual(['app', 'other'])
  })

  it('merges live runtimes first and hides cached entries shadowed by a live runtime', async () => {
    const root = path.join(localCacheRoot, 'workspaces', 'merged')
    const offlineRoot = path.join(localCacheRoot, 'workspaces', 'merged-offline')
    await fs.mkdir(root, { recursive: true })
    await fs.mkdir(offlineRoot, { recursive: true })
    await writeCachedProject({ projectKey: 'shadowed', projectRoot: root, generatedAt: '2026-12-01T00:00:00+00:00' })
    await writeCachedProject({ projectKey: 'offline-only', projectRoot: offlineRoot, generatedAt: '2026-11-01T00:00:00+00:00' })
    const registrationDir = path.join(localCacheRoot, 'runtime-registry')
    await fs.mkdir(registrationDir, { recursive: true })
    await fs.writeFile(
      path.join(registrationDir, 'shadowed:7001.json'),
      JSON.stringify({
        version: 1,
        instance_id: 'shadowed:7001',
        project_key: 'shadowed',
        app_name: 'shadowed-app',
        project_root: root,
        origin: 'http://127.0.0.1:8070',
        pid: 7001,
        last_seen_at: '2026-01-01T00:00:00Z',
      }),
      'utf8',
    )
    mockRuntimeProbe({
      'http://127.0.0.1:8070': { instance_id: 'shadowed:7001', project_key: 'shadowed' },
    })

    const projects = (await discoverProjects!()) as CachedProjectShape[]
    expect(projects.map((project) => [project.source, project.instance_id])).toEqual([
      ['live', 'shadowed:7001'],
      ['cache', 'cache:offline-only'],
    ])
  })

  it('resolves cached instance ids and rejects unknown or live-shaped ids', async () => {
    const root = path.join(localCacheRoot, 'workspaces', 'resolve')
    await fs.mkdir(root, { recursive: true })
    const viewPath = await writeCachedProject({ projectKey: 'resolve-me', projectRoot: root })

    const resolved = (await resolveCachedProject!('cache:resolve-me')) as CachedProjectShape | null
    expect(resolved?.view_path).toBe(viewPath)
    expect(await resolveCachedProject!('cache:unknown')).toBeNull()
    expect(await resolveCachedProject!('resolve-me:1234')).toBeNull()
  })

  it('changes the cached artifact signal when the view file content changes', async () => {
    const root = path.join(localCacheRoot, 'workspaces', 'rewrite')
    await fs.mkdir(root, { recursive: true })
    const viewPath = await writeCachedProject({ projectKey: 'rewrite', projectRoot: root })
    const first = (await discoverCachedProjects!()) as CachedProjectShape[]
    clearCache?.()
    await fs.writeFile(viewPath, JSON.stringify({ ...getDemoArtifact('exhaustive'), extra: 'x' }), 'utf8')
    const second = (await discoverCachedProjects!()) as CachedProjectShape[]
    expect(second[0].artifacts_etag).not.toBe(first[0].artifacts_etag)
  })

  it('reflects a regenerated devtools_view.json in the cached artifact signal', async () => {
    const root = path.join(localCacheRoot, 'workspaces', 'regen')
    await fs.mkdir(root, { recursive: true })
    await writeCachedProject({ projectKey: 'regen', projectRoot: root, generatedAt: '2026-10-01T00:00:00+00:00' })
    const first = (await discoverCachedProjects!()) as CachedProjectShape[]
    clearCache?.()
    await writeCachedProject({ projectKey: 'regen', projectRoot: root, generatedAt: '2026-10-02T00:00:00+00:00' })
    const second = (await discoverCachedProjects!()) as CachedProjectShape[]
    expect(second[0].artifacts_etag).not.toBe(first[0].artifacts_etag)
    expect(second[0].last_seen_at).toBe('2026-10-02T00:00:00+00:00')
  })
})
