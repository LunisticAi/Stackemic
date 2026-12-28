import { spawnSync } from 'node:child_process'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resolveLiveRuntimeOrigin } from '../src/runtime-origin.js'

const REGISTRY_ENV_KEY = 'STACKEMIC_RUNTIME_REGISTRY_DIR'
const CACHE_ENV_KEY = 'STACKEMIC_CACHE_DIR'

let root: string
let registryDir: string
let previousRegistryDir: string | undefined
let previousCacheDir: string | undefined

function exitedPid(): number {
  const child = spawnSync(process.execPath, ['-e', ''])
  if (typeof child.pid !== 'number') throw new Error('failed to spawn a short-lived process')
  return child.pid
}

async function writeRuntime(name: string, record: Record<string, unknown>): Promise<void> {
  await fs.mkdir(registryDir, { recursive: true })
  await fs.writeFile(
    path.join(registryDir, `${name}.json`),
    JSON.stringify({
      version: 1,
      instance_id: `demo:${String(record.pid ?? process.pid)}`,
      project_key: 'demo',
      app_name: 'demo',
      project_root: '/tmp/demo',
      cache_dir: '/tmp/demo/.cache/stackemic/projects/demo',
      origin: 'http://127.0.0.1:8000',
      pid: process.pid,
      registered_at: '2026-10-08T10:00:00+00:00',
      last_seen_at: '2026-10-08T10:00:00+00:00',
      ...record,
    }),
  )
}

describe('resolveLiveRuntimeOrigin', () => {
  beforeEach(async () => {
    previousRegistryDir = process.env[REGISTRY_ENV_KEY]
    previousCacheDir = process.env[CACHE_ENV_KEY]
    root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-runtime-origin-'))
    registryDir = path.join(root, 'registry')
    process.env[REGISTRY_ENV_KEY] = registryDir
    process.env[CACHE_ENV_KEY] = path.join(root, 'cache')
  })

  afterEach(async () => {
    if (previousRegistryDir === undefined) delete process.env[REGISTRY_ENV_KEY]
    else process.env[REGISTRY_ENV_KEY] = previousRegistryDir
    if (previousCacheDir === undefined) delete process.env[CACHE_ENV_KEY]
    else process.env[CACHE_ENV_KEY] = previousCacheDir
    await fs.rm(root, { recursive: true, force: true })
  })

  it('returns the origin registered by a live runtime for the project key', async () => {
    await writeRuntime('live', { origin: 'http://127.0.0.1:8123' })

    await expect(resolveLiveRuntimeOrigin('demo')).resolves.toBe('http://127.0.0.1:8123')
  })

  it('finds a runtime whose project keeps its artifacts in another cache directory', async () => {
    await writeRuntime('live', {
      project_key: 'my app',
      origin: 'http://localhost:9001',
      cache_dir: path.join(root, 'elsewhere', 'projects', 'my-app'),
    })

    await expect(resolveLiveRuntimeOrigin('my app')).resolves.toBe('http://localhost:9001')
  })

  it('returns null when the registry is missing or has no record for the key', async () => {
    await expect(resolveLiveRuntimeOrigin('demo')).resolves.toBeNull()

    await fs.mkdir(registryDir, { recursive: true })
    await expect(resolveLiveRuntimeOrigin('demo')).resolves.toBeNull()
  })

  it('ignores records from exited processes', async () => {
    await writeRuntime('dead', { pid: exitedPid(), origin: 'http://127.0.0.1:8001' })

    await expect(resolveLiveRuntimeOrigin('demo')).resolves.toBeNull()
  })

  it('ignores records for another project key and unsupported origins', async () => {
    await writeRuntime('other-key', { project_key: 'other', origin: 'http://127.0.0.1:8001' })
    await writeRuntime('remote', { origin: 'http://10.0.0.5:8002' })
    await writeRuntime('https', { origin: 'https://127.0.0.1:8003' })
    await writeRuntime('no-port', { origin: 'http://127.0.0.1' })
    await writeRuntime('with-path', { origin: 'http://127.0.0.1:8004/api' })
    await writeRuntime('not-a-url', { origin: 'not a url' })
    await fs.writeFile(path.join(registryDir, 'broken.json'), '{')
    await fs.writeFile(path.join(registryDir, 'notes.txt'), 'ignored')

    await expect(resolveLiveRuntimeOrigin('demo')).resolves.toBeNull()
  })

  it('selects the most recently seen live runtime', async () => {
    await writeRuntime('older', {
      origin: 'http://127.0.0.1:8001',
      last_seen_at: '2026-10-08T10:00:00+00:00',
    })
    await writeRuntime('newer', {
      origin: 'http://[::1]:8002',
      last_seen_at: '2026-10-08T10:05:00+00:00',
    })
    await writeRuntime('newest-but-dead', {
      pid: exitedPid(),
      origin: 'http://127.0.0.1:8003',
      last_seen_at: '2026-10-08T10:10:00+00:00',
    })

    await expect(resolveLiveRuntimeOrigin('demo')).resolves.toBe('http://[::1]:8002')
  })

  it('keeps an explicit default port that the backend registered', async () => {
    await writeRuntime('port-80', { origin: 'http://localhost:80' })

    await expect(resolveLiveRuntimeOrigin('demo')).resolves.toBe('http://localhost:80')
  })

  it('rejects an empty project key', async () => {
    await expect(resolveLiveRuntimeOrigin('  ')).resolves.toBeNull()
  })
})
