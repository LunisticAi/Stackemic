import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'
import { createServer as createHttpServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import fs from 'node:fs/promises'
import path from 'node:path'

import { createServer as createViteServer } from 'vite'

import { clearProjectsDiscoveryCache } from '../runtimeCatalog'
import { artifactsMiddleware } from '../stackemicMiddleware'
import { getDemoArtifact } from '../src/mockArtifacts'
import { asMutableArray, asMutableRecord, childRecord } from './mutableRecord'

type TestServer = Awaited<ReturnType<typeof createViteServer>>

function buildViewPayload() {
  return getDemoArtifact('exhaustive')
}

describe('stackemic view middleware', () => {
  let upstreamServer: ReturnType<typeof createHttpServer> | null = null
  let viteServer: TestServer | null = null
  let vitePort = 0
  let cacheRoot = ''
  let upstreamPort = 0
  let upstreamStatus = 200
  let upstreamPayload: unknown = null
  let upstreamEtag: string | null = '"core-v5-etag-1"'
  let runtimeProbeCount = 0
  let viewFetchCount = 0

  beforeAll(async () => {
    upstreamServer = createHttpServer((req, res) => {
      if (typeof req.url === 'string' && req.url.startsWith('/_stackemic/runtime')) {
        runtimeProbeCount += 1
        if (req.headers['x-bad-identity']) {
          res.statusCode = 500
          res.end('{}')
          return
        }

        res.statusCode = 200
        res.setHeader('content-type', 'application/json')
        res.end(
          JSON.stringify({
            version: 1,
            instance_id: 'app-1234:4242',
            project_key: 'app-1234',
            app_name: 'primary',
            pid: 4242,
            last_seen_at: '2026-04-02T10:00:00Z',
          }),
        )
        return
      }

      if (req.url === '/_stackemic/devtools/view') {
        viewFetchCount += 1
        res.statusCode = upstreamStatus
        res.setHeader('content-type', 'application/json')
        if (upstreamStatus === 200) {
          if (upstreamEtag) res.setHeader('etag', upstreamEtag)
          res.end(JSON.stringify(upstreamPayload ?? buildViewPayload()))
          return
        }

        res.end('{}')
        return
      }

      res.statusCode = 404
      res.end('{}')
    })

    await new Promise<void>((resolve) => {
      upstreamServer!.listen(0, '127.0.0.1', () => resolve())
    })
    upstreamPort = (upstreamServer.address() as AddressInfo).port

    await fs.mkdtemp(path.join(process.cwd(), '.tmp-devtools-view-')).then((dir) => {
      cacheRoot = dir
      process.env.STACKEMIC_CACHE_DIR = dir
      process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = path.join(dir, 'runtime-registry')
    })
    vi.spyOn(process, 'kill').mockImplementation(() => true)
    const catalogDir = path.join(cacheRoot, 'runtime-registry')
    await fs.mkdir(catalogDir, { recursive: true })
    await fs.writeFile(
      path.join(catalogDir, 'app-1234:4242.json'),
      JSON.stringify({
        version: 1,
        instance_id: 'app-1234:4242',
        project_key: 'app-1234',
        app_name: 'primary',
        project_root: '/tmp/workspaces/primary-workspace',
        origin: `http://127.0.0.1:${upstreamPort}`,
        pid: 4242,
        last_seen_at: '2026-04-02T10:00:00Z',
        artifacts_etag: 'registry-etag-1',
        artifacts_updated_at: '2026-04-02T10:00:00Z',
      }),
      'utf8',
    )

    const cachedProjectRoot = path.join(cacheRoot, 'workspaces', 'offline-workspace')
    await fs.mkdir(cachedProjectRoot, { recursive: true })
    const cachedProjectDir = path.join(cacheRoot, 'projects', 'offline-app')
    await fs.mkdir(cachedProjectDir, { recursive: true })
    const cachedViewPath = path.join(cachedProjectDir, 'devtools_view.json')
    await fs.writeFile(
      cachedViewPath,
      JSON.stringify({ ...buildViewPayload(), generated_at: '2026-10-02T14:51:56+00:00' }),
      'utf8',
    )
    await fs.writeFile(
      path.join(cachedProjectDir, 'meta.json'),
      JSON.stringify({
        artifacts: {
          devtools_view: { path: cachedViewPath, type: 'json', written_at: '2026-10-02T14:51:56+00:00' },
        },
        project_key: 'offline-app',
        project_root: cachedProjectRoot,
        source: 'runtime',
        updated_at: '2026-10-02T14:53:50+00:00',
      }),
      'utf8',
    )

    const projectRoot = path.resolve(process.cwd(), '.')
    viteServer = await createViteServer({
      configFile: false,
      appType: 'custom',
      root: projectRoot,
      plugins: [artifactsMiddleware()],
      optimizeDeps: {
        noDiscovery: true,
        include: [],
      },
      server: {
        port: 0,
        host: '127.0.0.1',
        strictPort: false,
      },
    })

    await viteServer.listen()
    vitePort = (viteServer.httpServer!.address() as AddressInfo).port

    expect(cacheRoot).toBeTruthy()
  }, 30000)

  afterAll(async () => {
    vi.restoreAllMocks()
    delete process.env.STACKEMIC_CACHE_DIR
    delete process.env.STACKEMIC_RUNTIME_REGISTRY_DIR
    await Promise.all([
      viteServer ? viteServer.close() : Promise.resolve(),
      new Promise<void>((resolve) => {
        if (!upstreamServer) return resolve()
        upstreamServer.close(() => resolve())
      }),
    ])
    if (cacheRoot) {
      await fs.rm(cacheRoot, { recursive: true, force: true })
    }
  }, 30000)

  it('rejects requests without instance_id', async () => {
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view`)
    expect(response.status).toBe(400)
  }, 15000)

  it('returns 404 for unknown runtime', async () => {
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=nope`)
    expect(response.status).toBe(404)
  }, 15000)

  it('resolves stale runtime ids to the current runtime for the same project', async () => {
    const response = await fetch(
      `http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234%3A1111&project_key=app-1234`,
    )
    expect(response.status).toBe(200)
    expect(response.headers.get('x-stackemic-instance')).toBe('app-1234:4242')

    const payload = asMutableRecord(await response.json())
    expect(payload.version).toBe(5)
  }, 15000)

  it('proxies DevTools V5 payloads from the selected live runtime', async () => {
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`)
    expect(response.status).toBe(200)
    expect(response.headers.get('etag')).toBe('"core-v5-etag-1"')

    const payload = asMutableRecord(await response.json())
    expect(payload.version).toBe(5)
    expect(childRecord(childRecord(payload, 'endpoints'), 'Billing.create_invoice').stack_id).toBe('demo_exhaustive:Billing')
    expect(payload).toEqual(buildViewPayload())
  }, 15000)

  it('returns 304 for unchanged /stackemic/view payloads when If-None-Match matches', async () => {
    const first = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`)
    expect(first.status).toBe(200)
    const etag = first.headers.get('etag')
    expect(etag).toBeTruthy()
    const viewRequestsBefore = viewFetchCount

    const second = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`, {
      headers: { 'If-None-Match': String(etag) },
    })
    expect(second.status).toBe(304)
    expect(second.headers.get('x-stackemic-runtime-origin')).toBe(`http://127.0.0.1:${upstreamPort}`)
    expect(viewFetchCount).toBe(viewRequestsBefore + 1)
  }, 15000)

  it('returns 304 for unchanged /stackemic/projects payloads when If-None-Match matches', async () => {
    const first = await fetch(`http://127.0.0.1:${vitePort}/stackemic/projects`)
    expect(first.status).toBe(200)
    const payload = asMutableRecord(await first.json())
    const projects = asMutableArray(payload.projects)
    expect(asMutableRecord(projects[0]).artifacts_etag).toBe('registry-etag-1')
    const etag = first.headers.get('etag')
    expect(etag).toBeTruthy()
    const probesBefore = runtimeProbeCount

    const second = await fetch(`http://127.0.0.1:${vitePort}/stackemic/projects`, {
      headers: { 'If-None-Match': String(etag) },
    })
    expect(second.status).toBe(304)
    expect(runtimeProbeCount).toBe(probesBefore)
  }, 15000)

  it('adapter documentation forwards validated upstream V5 ETag', async () => {
    const before = viewFetchCount
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`)
    expect(response.status).toBe(200)
    expect(response.headers.get('etag')).toBe('"core-v5-etag-1"')
    const payload = asMutableRecord(await response.json())
    expect(payload.version).toBe(5)
    expect(payload).toHaveProperty('route_endpoint_ids')
    expect(payload).toHaveProperty('adapter_documents')
    expect(response.headers.get('x-stackemic-runtime-origin')).toBe(`http://127.0.0.1:${upstreamPort}`)
    expect(viewFetchCount).toBe(before + 1)
  }, 15000)

  it('adapter documentation validates upstream before honoring a matching catalog ETag', async () => {
    upstreamPayload = { version: 5 }
    const before = viewFetchCount
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`, {
      headers: { 'If-None-Match': 'registry-etag-1' },
    })
    expect(response.status).toBe(503)
    expect(viewFetchCount).toBe(before + 1)
    upstreamPayload = null
  }, 15000)

  it('adapter documentation forwards documentation-only changes with upstream ETag', async () => {
    upstreamPayload = structuredClone(buildViewPayload())
    upstreamEtag = '"core-doc-etag-2"'
    childRecord(childRecord(upstreamPayload as Record<string, unknown>, 'adapter_documents'), 'starlette').description = 'Updated documentation only.'

    try {
      const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`, {
        headers: { 'If-None-Match': '"core-v5-etag-1"' },
      })
      expect(response.status).toBe(200)
      expect(response.headers.get('etag')).toBe('"core-doc-etag-2"')
      expect(response.headers.get('x-stackemic-runtime-origin')).toBe(`http://127.0.0.1:${upstreamPort}`)
      const payload = asMutableRecord(await response.json())
      expect(childRecord(payload, 'adapter_documents').starlette).toHaveProperty('description', 'Updated documentation only.')
    } finally {
      upstreamPayload = null
      upstreamEtag = '"core-v5-etag-1"'
    }
  }, 15000)

  it('adapter documentation validates malformed payload before honoring matching core ETag', async () => {
    upstreamPayload = { version: 5 }
    upstreamEtag = '"core-v5-etag-1"'
    try {
      const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`, {
        headers: { 'If-None-Match': '"core-v5-etag-1"' },
      })
      expect(response.status).toBe(503)
    } finally {
      upstreamPayload = null
    }
  }, 15000)

  it('adapter documentation rejects upstream responses without ETag', async () => {
    upstreamEtag = null
    try {
      const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`)
      expect(response.status).toBe(503)
    } finally {
      upstreamEtag = '"core-v5-etag-1"'
    }
  }, 15000)

  it('returns 503 when selected runtime view endpoint fails', async () => {
    upstreamStatus = 503
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`)
    expect(response.status).toBe(503)
    upstreamStatus = 200
  }, 15000)

  it('lists cached projects after live runtimes without exposing filesystem paths', async () => {
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/projects`)
    expect(response.status).toBe(200)
    const projects = asMutableArray(asMutableRecord(await response.json()).projects).map(asMutableRecord)
    expect(projects.map((project) => [project.source, project.instance_id])).toEqual([
      ['live', 'app-1234:4242'],
      ['cache', 'cache:offline-app'],
    ])
    expect(projects[1].display_name).toBe('offline-workspace')
    expect(projects[1].last_seen_at).toBe('2026-10-02T14:51:56+00:00')
    expect(projects[1].artifacts_etag).toMatch(/^".+"$/)
    expect(projects[1].view_path).toBeUndefined()
    expect(projects[0].origin).toBeUndefined()
  }, 15000)

  it('serves cached DevTools V5 payloads without a runtime origin', async () => {
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=cache:offline-app`)
    expect(response.status).toBe(200)
    expect(response.headers.get('x-stackemic-instance')).toBe('cache:offline-app')
    expect(response.headers.get('x-stackemic-source')).toBe('cache')
    expect(response.headers.get('x-stackemic-runtime-origin')).toBeNull()
    expect(response.headers.get('cache-control')).toBe('no-store, max-age=0')
    const etag = response.headers.get('etag')
    expect(etag).toMatch(/^".+"$/)

    const payload = asMutableRecord(await response.json())
    expect(payload.version).toBe(5)
    expect(payload.generated_at).toBe('2026-10-02T14:51:56+00:00')

    const unchanged = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=cache:offline-app`, {
      headers: { 'If-None-Match': String(etag) },
    })
    expect(unchanged.status).toBe(304)
    expect(unchanged.headers.get('etag')).toBe(etag)
    expect(unchanged.headers.get('x-stackemic-runtime-origin')).toBeNull()
  }, 15000)

  it('labels live view responses with their source', async () => {
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=app-1234:4242`)
    expect(response.status).toBe(200)
    expect(response.headers.get('x-stackemic-source')).toBe('live')
  }, 15000)

  it('returns 404 for unknown cached projects', async () => {
    const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=cache:nope`)
    expect(response.status).toBe(404)
  }, 15000)

  it('returns 503 when a listed cached view is not a valid DevTools V5 payload', async () => {
    const viewPath = path.join(cacheRoot, 'projects', 'offline-app', 'devtools_view.json')
    const original = await fs.readFile(viewPath, 'utf8')
    await fs.writeFile(viewPath, JSON.stringify({ version: 5, generated_at: '2026-10-01T10:00:00+00:00' }), 'utf8')
    clearProjectsDiscoveryCache()
    try {
      const listing = await fetch(`http://127.0.0.1:${vitePort}/stackemic/projects`)
      const payload = (await listing.json()) as { projects: Array<{ instance_id: string }> }
      expect(payload.projects.some((project) => project.instance_id === 'cache:offline-app')).toBe(true)
      const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=cache:offline-app`)
      expect(response.status).toBe(503)
    } finally {
      await fs.writeFile(viewPath, original, 'utf8')
      clearProjectsDiscoveryCache()
    }
  }, 15000)

  it('returns 503 when a discovered cached view can no longer be read', async () => {
    const viewPath = path.join(cacheRoot, 'projects', 'offline-app', 'devtools_view.json')
    const original = await fs.readFile(viewPath, 'utf8')
    clearProjectsDiscoveryCache()
    const warm = await fetch(`http://127.0.0.1:${vitePort}/stackemic/projects`)
    expect(warm.status).toBe(200)
    await fs.rm(viewPath)
    try {
      const response = await fetch(`http://127.0.0.1:${vitePort}/stackemic/view?instance_id=cache:offline-app`)
      expect(response.status).toBe(503)
    } finally {
      await fs.writeFile(viewPath, original, 'utf8')
      clearProjectsDiscoveryCache()
    }
  }, 15000)
})
