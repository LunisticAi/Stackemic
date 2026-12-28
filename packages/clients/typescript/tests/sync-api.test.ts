import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { afterEach, describe, expect, it } from 'vitest'

import * as stackemicBrowser from '../src/browser.js'
import { sync } from '../src/node.js'
import { makeStrictArtifact } from './helpers/strict-fixture.js'

let tmp: string

afterEach(async () => {
  if (tmp) await fs.rm(tmp, { recursive: true, force: true })
})

describe('public sync API', () => {
  it('syncs from explicit options without the legacy syncClient name', async () => {
    tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-sync-api-'))
    const artifactsFile = path.join(tmp, 'stackemic.artifacts.json')
    const outDir = path.join(tmp, 'out')
    await fs.writeFile(
      artifactsFile,
      JSON.stringify(makeStrictArtifact({ base_url: '/explicit' }), null, 2),
    )

    const { changed } = await sync({ artifactsFile, outDir })

    expect(changed).toBe(true)
    expect('syncClient' in stackemicBrowser).toBe(false)
    const written = JSON.parse(await fs.readFile(path.join(outDir, 'stackemic.artifacts.json'), 'utf8'))
    expect(written.base_url).toBe('/explicit')
  })

  it('keeps sync off the browser-safe root surface', () => {
    expect('sync' in stackemicBrowser).toBe(false)
  })
})
