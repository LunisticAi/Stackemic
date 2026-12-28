import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { loadStrictArtifactsForProjectKey } from '../../src/project-cache.js'
import { makeStrictArtifact } from '../helpers/strict-fixture.js'
import { CLIENTS_META_ARTIFACTS, writeClientsIndex } from '../helpers/clients-index.js'

const ENV_KEY = 'STACKEMIC_CACHE_DIR'
let root: string
let previous: string | undefined

async function writeProject(clients: Record<string, string>, defaultName: string) {
  const projectDir = path.join(root, 'projects', 'demo')
  await fs.mkdir(path.join(projectDir, 'clients'), { recursive: true })
  await writeClientsIndex(projectDir, clients, defaultName)
  await fs.writeFile(
    path.join(projectDir, 'meta.json'),
    JSON.stringify({
      project_key: 'demo',
      updated_at: '2026-12-21T10:00:00Z',
      artifacts: CLIENTS_META_ARTIFACTS,
    }),
  )
  return projectDir
}

describe('named clients in the project cache', () => {
  beforeEach(async () => {
    previous = process.env[ENV_KEY]
    root = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-named-clients-'))
    process.env[ENV_KEY] = root
    const projectDir = await writeProject(
      { demo: 'stackemic.artifacts.json', browser: 'clients/browser.artifacts.json' },
      'demo',
    )
    await fs.writeFile(
      path.join(projectDir, 'stackemic.artifacts.json'),
      JSON.stringify(makeStrictArtifact({ base_url: '/full' })),
    )
    await fs.writeFile(
      path.join(projectDir, 'clients/browser.artifacts.json'),
      JSON.stringify(makeStrictArtifact({ base_url: '/browser' })),
    )
  })

  afterEach(async () => {
    if (previous === undefined) delete process.env[ENV_KEY]
    else process.env[ENV_KEY] = previous
    await fs.rm(root, { recursive: true, force: true })
  })

  it('loads the default client without a name', async () => {
    const loaded = await loadStrictArtifactsForProjectKey('demo')

    expect(loaded?.source.client).toBe('demo')
    expect(loaded?.payload.base_url).toBe('/full')
  })

  it('loads a named client', async () => {
    const loaded = await loadStrictArtifactsForProjectKey('demo', 'browser')

    expect(loaded?.source.client).toBe('browser')
    expect(loaded?.source.artifactPath).toMatch(/clients[\\/]browser\.artifacts\.json$/)
    expect(loaded?.payload.base_url).toBe('/browser')
  })

  it('rejects an unknown client with the defined names', async () => {
    await expect(loadStrictArtifactsForProjectKey('demo', 'missing')).rejects.toThrow(
      'Stackemic client "missing" is not defined for projectKey "demo". Defined clients: browser, demo.',
    )
  })

  it('gives each client its own sha', async () => {
    const full = await loadStrictArtifactsForProjectKey('demo')
    const browser = await loadStrictArtifactsForProjectKey('demo', 'browser')

    expect(full?.source.sha256).not.toBe(browser?.source.sha256)
  })
})
