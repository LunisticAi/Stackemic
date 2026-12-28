import fs from 'node:fs/promises'
import http from 'node:http'
import type { AddressInfo } from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { createLogger, createServer, type ViteDevServer } from 'vite'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { stackemic } from '../src/plugins/vite.js'
import { CLIENTS_META_ARTIFACTS, DEFAULT_ARTIFACT_FILE, writeClientsIndex } from './helpers/clients-index.js'

const ENV_KEY = 'STACKEMIC_CACHE_DIR'
const REGISTRY_ENV_KEY = 'STACKEMIC_RUNTIME_REGISTRY_DIR'
const VIRTUAL_URL = '/@id/virtual:stackemic'
const BROWSER_ENTRY = fileURLToPath(new URL('../src/browser.ts', import.meta.url))

type EndpointSpec = { id: string; path: string }

function contract(endpoints: EndpointSpec[]) {
  return {
    version: 3,
    generated_at: '2026-10-28T10:00:00Z',
    application: { id: 'demo', root: '/tmp/demo' },
    applications: {},
    base_url: '',
    endpoints: Object.fromEntries(
      endpoints.map(({ id, path: endpointPath }) => [
        id,
        {
          id,
          method: 'GET',
          path: endpointPath,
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
      ]),
    ),
    stacks: {
      'demo:Task': {
        export_name: 'TaskStack',
        model_name: 'Task',
        module: 'demo',
        primary_model_id: 'demo:Task',
        model_ids: ['demo:Task'],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: endpoints.map(({ id }) => id),
        methods: Object.fromEntries(
          endpoints.map(({ id, path: endpointPath }) => [
            id.replace('.', '_'),
            {
              endpoint_id: id,
              http_method: 'GET',
              path: endpointPath,
              path_params: [],
              query_params: [],
              has_body: false,
            },
          ]),
        ),
      },
    },
    exports: { TaskStack: 'demo:Task' },
    models: { 'demo:Task': { name: 'Task', module: 'demo' } },
    schemas: {},
  }
}

const INITIAL: EndpointSpec[] = [
  { id: 'Task.get', path: '/api/tasks' },
  { id: 'Task.events', path: '/api/tasks/events' },
]

let workRoot: string
let projectDir: string
let previousCacheDir: string | undefined
let previousRegistryDir: string | undefined
let registryDir: string
let servers: ViteDevServer[] = []
const backends: http.Server[] = []
const errors: string[] = []

async function writeContract(endpoints: EndpointSpec[], space?: number): Promise<void> {
  // The backend publishes with an atomic rename, so the watcher sees a rename.
  const target = path.join(projectDir, DEFAULT_ARTIFACT_FILE)
  const temporary = `${target}.tmp`
  await fs.writeFile(temporary, JSON.stringify(contract(endpoints), null, space))
  await fs.rename(temporary, target)
}

async function waitFor(check: () => boolean | Promise<boolean>, timeoutMs = 5000): Promise<void> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (await check()) return
    await new Promise((resolve) => setTimeout(resolve, 20))
  }
  throw new Error('waitFor timed out')
}

const settle = (ms = 400) => new Promise((resolve) => setTimeout(resolve, ms))

async function startVite(
  extra: { middleware: boolean } = { middleware: true },
  client?: string,
): Promise<ViteDevServer> {
  const frontendRoot = path.join(workRoot, 'frontend')
  await fs.mkdir(frontendRoot, { recursive: true })
  await fs.writeFile(path.join(frontendRoot, 'index.html'), '<!doctype html><title>demo</title>')
  const logger = createLogger('silent')
  const vite = await createServer({
    root: frontendRoot,
    configFile: false,
    cacheDir: path.join(workRoot, 'vite-cache'),
    appType: 'custom',
    resolve: { alias: { '@stackemic/typescript/browser': BROWSER_ENTRY } },
    customLogger: {
      ...logger,
      error(message) {
        errors.push(message)
      },
    },
    plugins: [
      stackemic({ projectKey: 'demo', verbose: false, client }),
      { name: 'test:capture', configureServer: (server) => void servers.push(server) },
    ],
    server: extra.middleware
      ? { middlewareMode: true, hmr: false }
      : { host: '127.0.0.1', port: 0, strictPort: false, hmr: false },
  })
  if (!extra.middleware) await vite.listen()
  return vite
}

async function virtualModule(vite: ViteDevServer): Promise<string> {
  const result = await vite.transformRequest(VIRTUAL_URL)
  return result?.code ?? ''
}

describe('Vite dev server follows the cached contract', () => {
  beforeEach(async () => {
    previousCacheDir = process.env[ENV_KEY]
    previousRegistryDir = process.env[REGISTRY_ENV_KEY]
    workRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-vite-reload-'))
    const cacheRoot = path.join(workRoot, 'cache')
    process.env[ENV_KEY] = cacheRoot
    registryDir = path.join(workRoot, 'registry')
    process.env[REGISTRY_ENV_KEY] = registryDir
    projectDir = path.join(cacheRoot, 'projects', 'demo')
    await fs.mkdir(projectDir, { recursive: true })
    await fs.mkdir(registryDir, { recursive: true })
    await fs.writeFile(path.join(projectDir, DEFAULT_ARTIFACT_FILE), JSON.stringify(contract(INITIAL)))
    await writeClientsIndex(projectDir)
    await fs.writeFile(
      path.join(projectDir, 'meta.json'),
      JSON.stringify({
        project_key: 'demo',
        updated_at: '2026-10-28T10:00:00Z',
        artifacts: CLIENTS_META_ARTIFACTS,
      }),
    )
    errors.length = 0
    servers = []
  })

  afterEach(async () => {
    await servers.at(-1)?.close()
    for (const backend of backends.splice(0)) {
      await new Promise<void>((resolve) => backend.close(() => resolve()))
    }
    if (previousCacheDir === undefined) delete process.env[ENV_KEY]
    else process.env[ENV_KEY] = previousCacheDir
    if (previousRegistryDir === undefined) delete process.env[REGISTRY_ENV_KEY]
    else process.env[REGISTRY_ENV_KEY] = previousRegistryDir
    await fs.rm(workRoot, { recursive: true, force: true })
    vi.restoreAllMocks()
  })

  it('serves the new endpoint and drops the removed one after one full reload', async () => {
    const vite = await startVite()
    const send = vi.spyOn(vite.ws, 'send')
    const restart = vi.spyOn(vite, 'restart')
    const before = await virtualModule(vite)
    expect(before).toContain('Task.events')
    expect(before).not.toContain('Task.inbox')

    await writeContract([
      { id: 'Task.get', path: '/api/tasks' },
      { id: 'Task.inbox', path: '/api/tasks/inbox' },
    ])

    await waitFor(async () => (await virtualModule(vite)).includes('Task.inbox'))
    const after = await virtualModule(vite)
    expect(after).not.toContain('Task.events')
    expect(send.mock.calls.filter(([payload]) => (payload as { type?: string }).type === 'full-reload'))
      .toHaveLength(1)
    expect(restart).not.toHaveBeenCalled()
  })

  it('keeps serving the last valid module when the cache holds an invalid artifact', async () => {
    const vite = await startVite()
    const send = vi.spyOn(vite.ws, 'send')
    await virtualModule(vite)

    const invalid = { ...contract(INITIAL), version: 2 }
    await fs.writeFile(path.join(projectDir, DEFAULT_ARTIFACT_FILE), JSON.stringify(invalid))

    await waitFor(() => errors.length > 0)
    expect(errors[0]).toContain('Invalid Stackemic artifacts for projectKey "demo"')
    expect(await virtualModule(vite)).toContain('Task.events')
    expect(send).not.toHaveBeenCalled()

    await writeContract([{ id: 'Task.get', path: '/api/tasks' }, { id: 'Task.inbox', path: '/api/tasks/inbox' }])
    await waitFor(async () => (await virtualModule(vite)).includes('Task.inbox'))
  })

  it('does not reload when the payload hash is unchanged', async () => {
    const vite = await startVite()
    const send = vi.spyOn(vite.ws, 'send')
    const first = await vite.transformRequest(VIRTUAL_URL)

    await writeContract(INITIAL, 2)
    await settle()

    expect(send).not.toHaveBeenCalled()
    expect(await vite.transformRequest(VIRTUAL_URL)).toBe(first)
  })

  it('follows only the selected client artifact', async () => {
    await fs.mkdir(path.join(projectDir, 'clients'), { recursive: true })
    const browserPath = path.join(projectDir, 'clients', 'browser.artifacts.json')
    const adminPath = path.join(projectDir, 'clients', 'admin.artifacts.json')
    await fs.writeFile(browserPath, JSON.stringify(contract(INITIAL)))
    await fs.writeFile(adminPath, JSON.stringify(contract(INITIAL)))
    await writeClientsIndex(
      projectDir,
      {
        demo: DEFAULT_ARTIFACT_FILE,
        browser: 'clients/browser.artifacts.json',
        admin: 'clients/admin.artifacts.json',
      },
      'demo',
    )
    const vite = await startVite({ middleware: true }, 'browser')
    const send = vi.spyOn(vite.ws, 'send')
    expect(await virtualModule(vite)).toContain('Task.events')
    const reloads = () =>
      send.mock.calls.filter(([payload]) => (payload as { type?: string }).type === 'full-reload')

    await fs.writeFile(adminPath, JSON.stringify(contract([{ id: 'Task.get', path: '/api/tasks' }])))
    await settle()
    expect(reloads()).toHaveLength(0)

    await fs.writeFile(browserPath, JSON.stringify(contract([{ id: 'Task.get', path: '/api/tasks' }])))
    await waitFor(() => reloads().length === 1)
    expect(await virtualModule(vite)).not.toContain('Task.events')
  })

  it('does not reload in response to unrelated files in the project directory', async () => {
    const vite = await startVite()
    const send = vi.spyOn(vite.ws, 'send')
    await virtualModule(vite)

    await fs.writeFile(path.join(projectDir, 'notes.json'), '{}')
    await fs.writeFile(path.join(registryDir, 'live.json'), '{}')
    await settle()

    expect(send).not.toHaveBeenCalled()
  })

  it('restarts the dev server and proxies a new route prefix to the live runtime', async () => {
    const requests: string[] = []
    const backend = http.createServer((req, res) => {
      requests.push(String(req.url))
      res.setHeader('content-type', 'application/json')
      res.end(JSON.stringify({ url: req.url }))
    })
    await new Promise<void>((resolve) => backend.listen(0, '127.0.0.1', resolve))
    backends.push(backend)
    const now = new Date().toISOString()
    await fs.writeFile(
      path.join(registryDir, 'live.json'),
      JSON.stringify({
        version: 1,
        instance_id: `demo:${process.pid}`,
        project_key: 'demo',
        app_name: 'demo',
        project_root: workRoot,
        origin: `http://127.0.0.1:${(backend.address() as AddressInfo).port}`,
        pid: process.pid,
        registered_at: now,
        last_seen_at: now,
      }),
    )
    const vite = await startVite({ middleware: false })
    const firstAddress = vite.httpServer?.address() as AddressInfo
    expect((await fetch(`http://127.0.0.1:${firstAddress.port}/v2/things`)).status).toBe(404)

    await writeContract([...INITIAL, { id: 'Thing.list', path: '/v2/things' }])

    await waitFor(() => servers.length === 2 && servers[1]!.httpServer?.listening === true)
    const address = servers[1]!.httpServer?.address() as AddressInfo
    const response = await fetch(`http://127.0.0.1:${address.port}/v2/things`)

    expect(response.status).toBe(200)
    await expect(response.json()).resolves.toEqual({ url: '/v2/things' })
    expect(requests).toEqual(['/v2/things'])
  }, 15000)
})
