import fs from 'node:fs/promises'
import http from 'node:http'
import type { AddressInfo } from 'node:net'
import os from 'node:os'
import path from 'node:path'

import { createServer, type ViteDevServer } from 'vite'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { stackemic } from '../src/plugins/vite.js'
import { CLIENTS_META_ARTIFACTS, DEFAULT_ARTIFACT_FILE, writeClientsIndex } from './helpers/clients-index.js'

const ENV_KEY = 'STACKEMIC_CACHE_DIR'
const REGISTRY_ENV_KEY = 'STACKEMIC_RUNTIME_REGISTRY_DIR'

type Backend = { server: http.Server; origin: string; requests: string[] }

let workRoot: string
let projectDir: string
let previousCacheDir: string | undefined
let previousRegistryDir: string | undefined
let registryDir: string
const backends: Backend[] = []
let vite: ViteDevServer | null = null

function strictArtifact() {
  return {
    version: 3,
    generated_at: '2026-10-08T10:00:00Z',
    application: { id: 'demo', root: '/tmp/demo' },
    applications: {},
    base_url: '',
    endpoints: {
      'Task.get': {
        id: 'Task.get',
        method: 'GET',
        path: '/api/tasks',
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
      'demo:Task': {
        export_name: 'TaskStack',
        model_name: 'Task',
        module: 'demo',
        primary_model_id: 'demo:Task',
        model_ids: ['demo:Task'],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: ['Task.get'],
        methods: {
          get: {
            endpoint_id: 'Task.get',
            http_method: 'GET',
            path: '/api/tasks',
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: { TaskStack: 'demo:Task' },
    models: { 'demo:Task': { name: 'Task', module: 'demo' } },
    schemas: {},
  }
}

async function startBackend(name: string): Promise<Backend> {
  const requests: string[] = []
  const server = http.createServer((req, res) => {
    requests.push(`${req.method} ${req.url} host=${req.headers.host}`)
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ backend: name, url: req.url }))
  })
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address() as AddressInfo
  const backend = { server, origin: `http://127.0.0.1:${port}`, requests }
  backends.push(backend)
  return backend
}

async function registerRuntime(origin: string): Promise<void> {
  const now = new Date().toISOString()
  await fs.writeFile(
    path.join(registryDir, 'live.json'),
    JSON.stringify({
      version: 1,
      instance_id: `demo:${process.pid}`,
      project_key: 'demo',
      app_name: 'demo',
      project_root: workRoot,
      origin,
      pid: process.pid,
      registered_at: now,
      last_seen_at: now,
    }),
  )
}

async function startVite(proxy?: Record<string, string>): Promise<string> {
  const frontendRoot = path.join(workRoot, 'frontend')
  await fs.mkdir(frontendRoot, { recursive: true })
  await fs.writeFile(path.join(frontendRoot, 'index.html'), '<!doctype html><title>demo</title>')
  vite = await createServer({
    root: frontendRoot,
    configFile: false,
    logLevel: 'silent',
    cacheDir: path.join(workRoot, 'vite-cache'),
    plugins: [stackemic({ projectKey: 'demo', verbose: false })],
    server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false, proxy },
  })
  await vite.listen()
  const address = vite.httpServer?.address() as AddressInfo
  return `http://127.0.0.1:${address.port}`
}

describe('Vite dev server with the live runtime proxy', () => {
  beforeEach(async () => {
    previousCacheDir = process.env[ENV_KEY]
    previousRegistryDir = process.env[REGISTRY_ENV_KEY]
    workRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-vite-proxy-'))
    const cacheRoot = path.join(workRoot, 'cache')
    process.env[ENV_KEY] = cacheRoot
    registryDir = path.join(workRoot, 'registry')
    process.env[REGISTRY_ENV_KEY] = registryDir
    projectDir = path.join(cacheRoot, 'projects', 'demo')
    await fs.mkdir(projectDir, { recursive: true })
    await fs.mkdir(registryDir, { recursive: true })
    await fs.writeFile(path.join(projectDir, DEFAULT_ARTIFACT_FILE), JSON.stringify(strictArtifact()))
    await writeClientsIndex(projectDir)
    await fs.writeFile(
      path.join(projectDir, 'meta.json'),
      JSON.stringify({
        project_key: 'demo',
        updated_at: '2026-10-08T10:00:00Z',
        artifacts: CLIENTS_META_ARTIFACTS,
      }),
    )
  })

  afterEach(async () => {
    await vite?.close()
    vite = null
    for (const backend of backends.splice(0)) {
      await new Promise<void>((resolve) => backend.server.close(() => resolve()))
    }
    if (previousCacheDir === undefined) delete process.env[ENV_KEY]
    else process.env[ENV_KEY] = previousCacheDir
    if (previousRegistryDir === undefined) delete process.env[REGISTRY_ENV_KEY]
    else process.env[REGISTRY_ENV_KEY] = previousRegistryDir
    await fs.rm(workRoot, { recursive: true, force: true })
  })

  it('forwards API calls to the registered runtime with only the project key configured', async () => {
    const backend = await startBackend('first')
    await registerRuntime(backend.origin)
    const viteOrigin = await startVite()

    const response = await fetch(`${viteOrigin}/api/tasks?done=false`)

    expect(response.status).toBe(200)
    await expect(response.json()).resolves.toEqual({ backend: 'first', url: '/api/tasks?done=false' })
    expect(backend.requests).toEqual([
      `GET /api/tasks?done=false host=${new URL(backend.origin).host}`,
    ])
  })

  it('leaves frontend paths that only share the prefix text to Vite', async () => {
    const backend = await startBackend('first')
    await registerRuntime(backend.origin)
    const viteOrigin = await startVite()

    await fetch(`${viteOrigin}/apiary.html`)

    expect(backend.requests).toEqual([])
  })

  it('follows a backend restart on another port without restarting Vite', async () => {
    const first = await startBackend('first')
    await registerRuntime(first.origin)
    const viteOrigin = await startVite()
    await expect((await fetch(`${viteOrigin}/api/tasks`)).json()).resolves.toMatchObject({ backend: 'first' })

    const second = await startBackend('second')
    await registerRuntime(second.origin)

    await expect((await fetch(`${viteOrigin}/api/tasks`)).json()).resolves.toMatchObject({ backend: 'second' })
  })

  it('starts before the backend and connects once the runtime registers', async () => {
    const viteOrigin = await startVite()

    const unavailable = await fetch(`${viteOrigin}/api/tasks`)
    expect(unavailable.status).toBe(503)
    expect(unavailable.headers.get('retry-after')).toBe('1')
    await expect(unavailable.json()).resolves.toMatchObject({ detail: { code: 'runtime_not_ready' } })

    const backend = await startBackend('late')
    await registerRuntime(backend.origin)

    await expect((await fetch(`${viteOrigin}/api/tasks`)).json()).resolves.toMatchObject({ backend: 'late' })
  })

  it('answers the startup contract while a registered runtime refuses connections', async () => {
    const stopped = await startBackend('stopped')
    await new Promise<void>((resolve) => stopped.server.close(() => resolve()))
    backends.splice(backends.indexOf(stopped), 1)
    await registerRuntime(stopped.origin)
    const viteOrigin = await startVite()

    const refused = await fetch(`${viteOrigin}/api/tasks`)

    expect(refused.status).toBe(503)
    expect(refused.headers.get('retry-after')).toBe('1')
    await expect(refused.json()).resolves.toMatchObject({ detail: { code: 'runtime_not_ready' } })
  })

  it('keeps a user-defined proxy for the same prefix in charge', async () => {
    const registered = await startBackend('registered')
    const custom = await startBackend('custom')
    await registerRuntime(registered.origin)
    const viteOrigin = await startVite({ '/api': custom.origin })

    await expect((await fetch(`${viteOrigin}/api/tasks`)).json()).resolves.toMatchObject({ backend: 'custom' })
    expect(registered.requests).toEqual([])
  })
})
