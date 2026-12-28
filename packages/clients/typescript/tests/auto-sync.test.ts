import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { ensureGeneratedClient } from '../src/auto-sync.js'

describe('auto-sync guard rails', () => {
  let outDir: string

  beforeEach(async () => {
    outDir = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-out-'))
    delete process.env.STACKEMIC_DISABLE_AUTO_SYNC
    // @ts-ignore
    delete global.window
  })

  afterEach(async () => {
    // @ts-ignore
    delete global.window
  })

  it('is a no-op in a browser-like environment', async () => {
    // @ts-ignore
    global.window = {}
    await ensureGeneratedClient({ outputDir: outDir, artifactUrl: 'http://127.0.0.1:9/_stackemic/artifacts' })
    const files = await fs.readdir(outDir)
    expect(files.length).toBe(0)
  })

  it('respects STACKEMIC_DISABLE_AUTO_SYNC=1', async () => {
    process.env.STACKEMIC_DISABLE_AUTO_SYNC = '1'
    await ensureGeneratedClient({ outputDir: outDir, artifactUrl: 'http://127.0.0.1:9/_stackemic/artifacts' })
    const files = await fs.readdir(outDir)
    expect(files.length).toBe(0)
  })
})
