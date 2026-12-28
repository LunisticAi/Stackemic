import { beforeEach, describe, expect, it } from 'vitest'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { makeStrictArtifact } from './helpers/strict-fixture.js'
import { sync } from '../src/sync.js'

async function writeJson(file: string, obj: unknown) {
  await fs.mkdir(path.dirname(file), { recursive: true })
  await fs.writeFile(file, JSON.stringify(obj, null, 2))
}

function makeArtifacts(pathValue: string) {
  return makeStrictArtifact({
    endpoints: {
      'Ping.ping': {
        id: 'Ping.ping',
        method: 'GET',
        path: pathValue,
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'demo:Ping': {
        export_name: 'Ping',
        model_name: 'Ping',
        module: 'demo',
        methods: {
          ping: {
            endpoint_id: 'Ping.ping',
            http_method: 'GET',
            path: pathValue,
            path_params: [],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: {
      Ping: 'demo:Ping',
    },
    models: {
      'demo:Ping': {
        module: 'demo',
        name: 'Ping',
      },
    },
    schemas: {},
  })
}

describe('artifact file updates reflect in synced client artifacts', () => {
  let tmp: string
  let outDir: string
  let artifactsFile: string

  beforeEach(async () => {
    tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-'))
    outDir = path.join(tmp, 'out')
    artifactsFile = path.join(tmp, 'stackemic.artifacts.json')
    await fs.mkdir(outDir, { recursive: true })
  })

  it('rebuild sees route change (ping -> pong)', async () => {
    await writeJson(artifactsFile, makeArtifacts('/ping'))

    await sync({ artifactsFile, outDir })

    const outputPath = path.join(outDir, 'stackemic.artifacts.json')
    const first = JSON.parse(await fs.readFile(outputPath, 'utf8'))
    expect(first.version).toBe(3)
    expect(first.endpoints['Ping.ping'].path).toBe('/ping')

    await writeJson(artifactsFile, makeArtifacts('/pong'))

    await sync({ artifactsFile, outDir })
    const second = JSON.parse(await fs.readFile(outputPath, 'utf8'))
    expect(second.endpoints['Ping.ping'].path).toBe('/pong')
  })

  it('does not rewrite output when artifacts are unchanged', async () => {
    await writeJson(artifactsFile, makeArtifacts('/ping'))

    await sync({ artifactsFile, outDir })

    const outputPath = path.join(outDir, 'stackemic.artifacts.json')
    const firstStat = await fs.stat(outputPath)

    await new Promise((resolve) => setTimeout(resolve, 25))
    await sync({ artifactsFile, outDir })

    const secondStat = await fs.stat(outputPath)
    expect(secondStat.mtimeMs).toBe(firstStat.mtimeMs)
  })
})
