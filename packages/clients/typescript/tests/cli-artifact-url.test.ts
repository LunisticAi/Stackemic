import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { main } from '../src/cli.js'

describe('CLI artifact-url mode', () => {
  it('fails with non-zero exit when artifact URL is unavailable', async () => {
    const outDir = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cli-artifact-url-'))
    const code = await main([
      'sync',
      '--out',
      outDir,
      '--artifact-url',
      'http://127.0.0.1:9/_stackemic/artifacts',
    ])
    expect(code).toBe(1)
  })
})
