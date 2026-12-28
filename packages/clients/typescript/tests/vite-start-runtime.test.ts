import fs from 'node:fs/promises'
import http from 'node:http'
import type { AddressInfo } from 'node:net'
import os from 'node:os'
import path from 'node:path'

import { createServer, type ViteDevServer } from 'vite'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { stackemic } from '../src/plugins/vite.js'
import { CLIENTS_META_ARTIFACTS, DEFAULT_ARTIFACT_FILE, writeClientsIndex } from './helpers/clients-index.js'

const ENV_KEYS = [
  'STACKEMIC_CACHE_DIR',
  'STACKEMIC_RUNTIME_REGISTRY_DIR',
  'PATH',
  'FAKE_LAUNCH_RECORD',
  'FAKE_LAUNCH_DELAY_MS',
  'FAKE_LAUNCH_EXIT',
  'STACKEMIC_RUNTIME_PROFILE',
] as const

// Stands in for the Stackemic CLI: `stackemic launch <app> asgi` records how it
// was called, then serves the leased listener on the requested loopback port
// until it is stopped.
const FAKE_CLI = `#!${process.execPath}
const fs = require('node:fs')
const http = require('node:http')
const args = process.argv.slice(2)
fs.appendFileSync(process.env.FAKE_LAUNCH_RECORD, JSON.stringify({
  pid: process.pid,
  cli: process.argv[1],
  args,
  profile: process.env.STACKEMIC_RUNTIME_PROFILE ?? null,
}) + '\\n')
if (process.env.FAKE_LAUNCH_EXIT) {
  process.stderr.write('Error: code=application_runtime_identity_conflict; fake launcher failure\\n')
  process.exit(Number(process.env.FAKE_LAUNCH_EXIT))
}
const host = args[args.indexOf('--host') + 1]
const port = Number(args[args.indexOf('--port') + 1])
setTimeout(() => {
  http.createServer((req, res) => {
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ backend: 'started', url: req.url }))
  }).listen(port, host)
}, Number(process.env.FAKE_LAUNCH_DELAY_MS || 0))
process.on('SIGINT', () => process.exit(0))
`

type LaunchRecord = { pid: number; cli: string; args: string[]; profile: string | null }

let workRoot: string
let backendRoot: string
let registryDir = ''
let projectDir: string
let recordPath: string
let previousEnv: Record<string, string | undefined>
let vite: ViteDevServer | null = null
const strayServers: http.Server[] = []

function strictArtifact() {
  return {
    version: 3,
    generated_at: '2026-11-29T10:00:00Z',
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
    stacks: {},
    exports: {},
    models: {},
    schemas: {},
  }
}

async function writeMeta(projectRoot: string | null): Promise<void> {
  await fs.writeFile(
    path.join(projectDir, 'meta.json'),
    JSON.stringify({
      project_key: 'demo',
      ...(projectRoot ? { project_root: projectRoot } : {}),
      updated_at: '2026-11-29T10:00:00Z',
      artifacts: CLIENTS_META_ARTIFACTS,
    }),
  )
}

async function installFakeCli(directory: string): Promise<string> {
  await fs.mkdir(directory, { recursive: true })
  const cli = path.join(directory, 'stackemic')
  await fs.writeFile(cli, FAKE_CLI, { mode: 0o755 })
  return cli
}

const venvBin = (root: string) => path.join(root, '.venv', 'bin')

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0)
    return true
  } catch {
    return false
  }
}

async function eventually<T>(read: () => Promise<T | null> | T | null, describe: string): Promise<T> {
  const deadline = Date.now() + 10000
  while (Date.now() < deadline) {
    const value = await read()
    if (value !== null && value !== undefined) return value
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
  throw new Error(`Timed out waiting for ${describe}`)
}

async function launchRecords(): Promise<LaunchRecord[]> {
  try {
    const text = await fs.readFile(recordPath, 'utf8')
    return text.trim().split('\n').filter(Boolean).map((line) => JSON.parse(line) as LaunchRecord)
  } catch {
    return []
  }
}

async function startVite(startRuntime: boolean, root = path.join(workRoot, 'frontend')): Promise<string> {
  await fs.mkdir(root, { recursive: true })
  await fs.writeFile(path.join(root, 'index.html'), '<!doctype html><title>demo</title>')
  vite = await createServer({
    root,
    configFile: false,
    logLevel: 'silent',
    cacheDir: path.join(workRoot, 'vite-cache'),
    plugins: [stackemic({ projectKey: 'demo', verbose: false, startRuntime })],
    server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false },
  })
  await vite.listen()
  const address = vite.httpServer?.address() as AddressInfo
  return `http://127.0.0.1:${address.port}`
}

async function startedResponse(viteOrigin: string): Promise<unknown> {
  return eventually(async () => {
    const response = await fetch(`${viteOrigin}/api/tasks`)
    return response.status === 200 ? response.json() : null
  }, 'the started runtime listener')
}

function captureErrors(): string[] {
  const errors: string[] = []
  vi.spyOn(console, 'error').mockImplementation((message: unknown) => {
    errors.push(String(message))
  })
  return errors
}

// The fake CLI is a POSIX script; Windows resolves .venv\\Scripts\\stackemic.exe.
describe.skipIf(process.platform === 'win32')('Vite dev server with startRuntime', () => {
  beforeEach(async () => {
    previousEnv = Object.fromEntries(ENV_KEYS.map((key) => [key, process.env[key]]))
    workRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-vite-start-'))
    const cacheRoot = path.join(workRoot, 'cache')
    process.env.STACKEMIC_CACHE_DIR = cacheRoot
    registryDir = path.join(workRoot, 'registry')
    process.env.STACKEMIC_RUNTIME_REGISTRY_DIR = registryDir
    await fs.mkdir(registryDir, { recursive: true })
    // Only the CLIs that a test installs can be found.
    process.env.PATH = path.join(workRoot, 'empty-path')
    projectDir = path.join(cacheRoot, 'projects', 'demo')
    await fs.mkdir(projectDir, { recursive: true })
    await fs.writeFile(path.join(projectDir, DEFAULT_ARTIFACT_FILE), JSON.stringify(strictArtifact()))
    await writeClientsIndex(projectDir)
    backendRoot = path.join(workRoot, 'backend')
    await writeMeta(backendRoot)
    recordPath = path.join(workRoot, 'launches.jsonl')
    process.env.FAKE_LAUNCH_RECORD = recordPath
  })

  afterEach(async () => {
    await vite?.close()
    vite = null
    for (const record of await launchRecords()) {
      if (isAlive(record.pid)) process.kill(record.pid, 'SIGKILL')
    }
    for (const server of strayServers.splice(0)) {
      await new Promise<void>((resolve) => server.close(() => resolve()))
    }
    for (const [key, value] of Object.entries(previousEnv)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
    vi.restoreAllMocks()
    await fs.rm(workRoot, { recursive: true, force: true })
  })

  it('starts the projectKey runtime with the backend .venv CLI and proxies to its listener', async () => {
    const cli = await installFakeCli(venvBin(backendRoot))
    const viteOrigin = await startVite(true)

    await expect(startedResponse(viteOrigin)).resolves.toEqual({ backend: 'started', url: '/api/tasks' })
    const records = await launchRecords()
    expect(records).toHaveLength(1)
    expect(records[0].cli).toBe(cli)
    expect(records[0].args.slice(0, 5)).toEqual(['launch', 'demo', 'asgi', '--host', '127.0.0.1'])
    expect(records[0].args[5]).toBe('--port')
    const port = Number(records[0].args[6])
    expect(Number.isInteger(port) && port > 0 && port < 65536).toBe(true)
  })

  it('finds the .venv CLI above the Vite root before the backend records its root', async () => {
    await writeMeta(null)
    const cli = await installFakeCli(venvBin(backendRoot))
    const viteOrigin = await startVite(true, path.join(backendRoot, 'web', 'app'))

    await startedResponse(viteOrigin)
    expect((await launchRecords())[0].cli).toBe(cli)
  })

  it('uses stackemic from PATH when the project has no .venv CLI', async () => {
    const binDirectory = path.join(workRoot, 'global-bin')
    await installFakeCli(binDirectory)
    process.env.PATH = binDirectory
    const viteOrigin = await startVite(true)

    await expect(startedResponse(viteOrigin)).resolves.toMatchObject({ backend: 'started' })
  })

  it('reports a missing Stackemic CLI', async () => {
    const errors = captureErrors()
    await startVite(true)

    const reported = await eventually(
      () => errors.find((message) => message.includes('did not start')) ?? null,
      'the missing CLI report',
    )
    expect(reported).toContain('"demo"')
    expect(reported).toContain('ENOENT')
    expect(reported).toContain('.venv')
  })

  it('starts nothing when startRuntime is false', async () => {
    await installFakeCli(venvBin(backendRoot))
    const viteOrigin = await startVite(false)

    const response = await fetch(`${viteOrigin}/api/tasks`)
    expect(response.status).toBe(503)
    await new Promise((resolve) => setTimeout(resolve, 300))
    expect(await launchRecords()).toEqual([])
  })

  it('ignores registered runtimes when it starts its own', async () => {
    await installFakeCli(venvBin(backendRoot))
    const registered: string[] = []
    const other = http.createServer((req, res) => {
      registered.push(String(req.url))
      res.end('{}')
    })
    await new Promise<void>((resolve) => other.listen(0, '127.0.0.1', resolve))
    strayServers.push(other)
    const now = new Date().toISOString()
    await fs.writeFile(
      path.join(registryDir, 'live.json'),
      JSON.stringify({
        version: 1,
        project_key: 'demo',
        origin: `http://127.0.0.1:${(other.address() as AddressInfo).port}`,
        pid: process.pid,
        registered_at: now,
        last_seen_at: now,
      }),
    )
    const viteOrigin = await startVite(true)

    await expect(startedResponse(viteOrigin)).resolves.toMatchObject({ backend: 'started' })
    expect(registered).toEqual([])
  })

  it('passes the inherited runtime profile to the launcher', async () => {
    await installFakeCli(venvBin(backendRoot))
    process.env.STACKEMIC_RUNTIME_PROFILE = 'inherited'
    const viteOrigin = await startVite(true)
    await startedResponse(viteOrigin)

    expect((await launchRecords())[0].profile).toBe('inherited')
  })

  it('answers the startup contract until the started listener accepts connections', async () => {
    await installFakeCli(venvBin(backendRoot))
    process.env.FAKE_LAUNCH_DELAY_MS = '1500'
    const viteOrigin = await startVite(true)

    const early = await fetch(`${viteOrigin}/api/tasks`)
    expect(early.status).toBe(503)
    expect(early.headers.get('retry-after')).toBe('1')
    await expect(early.json()).resolves.toMatchObject({ detail: { code: 'runtime_not_ready' } })

    await expect(startedResponse(viteOrigin)).resolves.toMatchObject({ backend: 'started' })
  })

  it('stops the launcher when the dev server closes', async () => {
    await installFakeCli(venvBin(backendRoot))
    const viteOrigin = await startVite(true)
    await startedResponse(viteOrigin)
    const [record] = await launchRecords()
    expect(isAlive(record.pid)).toBe(true)

    await vite?.close()
    vite = null

    await eventually(() => (isAlive(record.pid) ? null : true), 'the launcher to stop')
  })

  it('keeps one launcher across a dev server restart', async () => {
    await installFakeCli(venvBin(backendRoot))
    const viteOrigin = await startVite(true)
    await startedResponse(viteOrigin)
    const [first] = await launchRecords()

    await vite?.restart()
    await new Promise((resolve) => setTimeout(resolve, 300))

    expect(await launchRecords()).toHaveLength(1)
    expect(isAlive(first.pid)).toBe(true)
    const address = vite?.httpServer?.address() as AddressInfo
    await expect(startedResponse(`http://127.0.0.1:${address.port}`)).resolves.toMatchObject({ backend: 'started' })
  })

  it('does not start the runtime for a production build', async () => {
    await installFakeCli(venvBin(backendRoot))
    const plugin = stackemic({ projectKey: 'demo', verbose: false, startRuntime: true })
    const config = plugin.config as (config: object, env: { command: 'build'; mode: string }) => Promise<unknown>

    await config({}, { command: 'build', mode: 'production' })
    await new Promise((resolve) => setTimeout(resolve, 300))

    expect(await launchRecords()).toEqual([])
  })

  it('reports a launcher that exits while the dev server runs', async () => {
    await installFakeCli(venvBin(backendRoot))
    const errors = captureErrors()
    const forwarded: string[] = []
    const write = process.stderr.write.bind(process.stderr)
    vi.spyOn(process.stderr, 'write').mockImplementation(((chunk: string | Uint8Array, ...rest: unknown[]) => {
      forwarded.push(String(chunk))
      return (write as (...args: unknown[]) => boolean)(chunk, ...rest)
    }) as typeof process.stderr.write)
    process.env.FAKE_LAUNCH_EXIT = '3'
    const viteOrigin = await startVite(true)

    const reported = await eventually(
      () => errors.find((message) => message.includes('runtime launcher')) ?? null,
      'the launcher exit report',
    )
    expect(reported).toContain('"demo"')
    expect(reported).toContain('exited with code 3')
    // The cause that the launcher printed names the failure in the dev server log.
    expect(reported).toContain('application_runtime_identity_conflict')
    expect(forwarded.join('')).toContain('fake launcher failure')

    // The proxy no longer targets the port of the exited launcher.
    const response = await fetch(`${viteOrigin}/api/tasks`)
    expect(response.status).toBe(503)
    const body = (await response.json()) as { detail: { code: string; message: string } }
    expect(body.detail.code).toBe('runtime_not_ready')
    expect(body.detail.message).toContain('exited with code 3')
    expect(body.detail.message).toContain('application_runtime_identity_conflict')
  })
})

describe('Vite startRuntime option', () => {
  it.each([['yes'], [1], [null]])('rejects %j', (value) => {
    expect(() => stackemic({ projectKey: 'demo', startRuntime: value as unknown as boolean })).toThrow('startRuntime')
  })
})
