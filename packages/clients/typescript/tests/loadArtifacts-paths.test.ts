import { beforeEach, describe, expect, it } from 'vitest'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { sync } from '../src/sync.js'

async function writeJson(file: string, obj: unknown) {
  await fs.mkdir(path.dirname(file), { recursive: true })
  await fs.writeFile(file, JSON.stringify(obj, null, 2))
}

describe('sync strict artifact file mode', () => {
  let tmp: string
  let outDir: string

  beforeEach(async () => {
    tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-'))
    outDir = path.join(tmp, 'out')
  })

  it('loads strict artifacts from --artifacts-file and writes strict bundle', async () => {
    const strictPath = path.join(tmp, 'stackemic.artifacts.json')
    await writeJson(strictPath, {
      version: 3,
      generated_at: new Date().toISOString(),
      application: { id: 'test-app', root: '/tmp/test-app' },
      applications: {},
      base_url: '/api',
      endpoints: {
        'Ping.ping': {
          id: 'Ping.ping',
          method: 'GET',
          path: '/ping',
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
    })

    await sync({ artifactsFile: strictPath, outDir })

    const outArtifacts = JSON.parse(
      await fs.readFile(path.join(outDir, 'stackemic.artifacts.json'), 'utf8')
    )
    expect(outArtifacts.version).toBe(3)
    expect(Object.keys(outArtifacts.endpoints)).toHaveLength(1)
  })

  it('rejects malformed strict artifact files', async () => {
    const malformedPath = path.join(tmp, 'malformed.json')
    await writeJson(malformedPath, {
      version: 3,
      generated_at: new Date().toISOString(),
      application: { id: 'test-app', root: '/tmp/test-app' },
      applications: {},
      base_url: '/api',
      stacks: {},
      exports: {},
      models: {},
      schemas: {},
    })

    await expect(sync({ artifactsFile: malformedPath, outDir })).rejects.toThrow(
      'Missing endpoints'
    )
  })
})
