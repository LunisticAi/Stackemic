import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { createStackemicClient } from '../src/bundle.js'
import { generateClientModule } from '../src/module.js'
import { loadStrictArtifactsForProjectKey } from '../src/project-cache.js'

// The fixture is the cache that the Python writer produces for an application with
// two stacks and `clients.py`:
// `api.clients.client("browser", endpoints={"Task.list_tasks": {"name": "all"}})`.
const FIXTURE_ROOT = fileURLToPath(new URL('./fixtures/named-clients-cache', import.meta.url))
const ENV_KEY = 'STACKEMIC_CACHE_DIR'
let cacheRoot: string
let previous: string | undefined

describe('End-to-End: Python-written named client cache', () => {
  beforeEach(async () => {
    previous = process.env[ENV_KEY]
    cacheRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-named-cache-'))
    await fs.cp(FIXTURE_ROOT, cacheRoot, { recursive: true })
    process.env[ENV_KEY] = cacheRoot
  })

  afterEach(async () => {
    if (previous === undefined) delete process.env[ENV_KEY]
    else process.env[ENV_KEY] = previous
    await fs.rm(cacheRoot, { recursive: true, force: true })
  })

  it('keeps every endpoint in the default client', async () => {
    const loaded = await loadStrictArtifactsForProjectKey('named-clients-fixture')

    expect(loaded?.source.client).toBe('named-clients-fixture')
    expect(Object.keys(loaded?.payload.endpoints ?? {}).sort()).toEqual([
      'Note_list_notes',
      'Task_list_tasks',
    ])
  })

  it('generates a module without the unselected endpoints for a named client', async () => {
    const loaded = await loadStrictArtifactsForProjectKey('named-clients-fixture', 'browser')

    expect(loaded?.source.client).toBe('browser')
    const code = generateClientModule(loaded!.payload, [], 'esm')
    expect(code).toContain('Task_list_tasks')
    expect(code).not.toContain('Note_list_notes')
    expect(code).not.toContain('NoteStack')
  })

  it('exposes the method name that the client definition sets', async () => {
    const loaded = await loadStrictArtifactsForProjectKey('named-clients-fixture', 'browser')
    const bundle = createStackemicClient(loaded!.payload, { baseUrl: 'http://127.0.0.1:1' }) as Record<string, any>

    expect(typeof bundle.TaskStack.all).toBe('function')
    expect(bundle.TaskStack.list_tasks).toBeUndefined()
    expect(bundle.TaskStack.all.url()).toBe('http://127.0.0.1:1/task/tasks')
  })

  it('rejects a client that clients.py does not declare', async () => {
    await expect(loadStrictArtifactsForProjectKey('named-clients-fixture', 'admin')).rejects.toThrow(
      'Stackemic client "admin" is not defined for projectKey "named-clients-fixture". Defined clients: browser, named-clients-fixture.',
    )
  })
})
