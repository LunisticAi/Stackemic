import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { afterEach, describe, expect, it, vi } from 'vitest'

import { artifactUrlForClient } from '../../src/client-url.js'
import { sync } from '../../src/sync.js'
import { makeStrictArtifact } from '../helpers/strict-fixture.js'

describe('syncing a named client', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('adds the client to the artifact URL query', () => {
    expect(artifactUrlForClient('http://127.0.0.1:8000/_stackemic/artifacts')).toBe(
      'http://127.0.0.1:8000/_stackemic/artifacts',
    )
    expect(artifactUrlForClient('http://127.0.0.1:8000/_stackemic/artifacts?fresh=1', 'browser')).toBe(
      'http://127.0.0.1:8000/_stackemic/artifacts?fresh=1&client=browser',
    )
  })

  it('requests ?client=<name> from the runtime artifacts endpoint', async () => {
    const outDir = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-sync-client-'))
    const fetchMock = vi.fn(async () => {
      const body = JSON.stringify(makeStrictArtifact())
      return new Response(body, { status: 200, headers: { 'content-type': 'application/json' } })
    })
    vi.stubGlobal('fetch', fetchMock)
    vi.spyOn(console, 'log').mockImplementation(() => undefined)

    await sync({
      outDir,
      artifactUrl: 'http://127.0.0.1:8000/_stackemic/artifacts',
      client: 'browser',
    })

    expect(String(fetchMock.mock.calls[0]?.[0])).toBe(
      'http://127.0.0.1:8000/_stackemic/artifacts?client=browser',
    )
    await fs.rm(outDir, { recursive: true, force: true })
  })
})
