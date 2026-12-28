import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { main } from '../src/cli.js'

function strictArtifacts(baseUrl = '/api') {
  return {
    version: 3,
    generated_at: new Date().toISOString(),
    application: { id: 'test-app', root: '/tmp/test-app' },
    applications: {},
    base_url: baseUrl,
    endpoints: {
      'Item.list': {
        id: 'Item.list',
        method: 'GET',
        path: '/items',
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

describe('CLI sync', () => {
  it('writes artifact bundle from --artifacts-file', async () => {
    const workDir = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cli-'))
    const outDir = path.join(workDir, 'client-output')
    const artifactsFile = path.join(workDir, 'runtime-artifacts.json')

    await fs.writeFile(artifactsFile, JSON.stringify(strictArtifacts('/offline'), null, 2))

    const exitCode = await main(['sync', '--artifacts-file', artifactsFile, '--out', outDir])
    expect(exitCode).toBe(0)

    const artifactsPath = path.join(outDir, 'stackemic.artifacts.json')
    const bundle = JSON.parse(await fs.readFile(artifactsPath, 'utf8'))
    expect(bundle.version).toBe(3)
    expect(bundle.base_url).toBe('/offline')

    const declarations = await fs.readFile(path.join(outDir, 'stackemic.d.ts'), 'utf8')
    expect(declarations).toContain('declare module "stackemic"')
    expect(declarations).toContain('readonly "Item.list": {')
    expect(declarations).toContain(
      'StackemicRuntimeEndpointMap<StackemicGeneratedArtifacts>'
    )
  })

  it('does not accept removed hard-coded plugin flags', async () => {
    const workDir = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cli-plugin-'))
    const outDir = path.join(workDir, 'client-output')
    const artifactsFile = path.join(workDir, 'runtime-artifacts.json')

    await fs.writeFile(artifactsFile, JSON.stringify(strictArtifacts('/offline'), null, 2))

    const exitCode = await main(['sync', '--artifacts-file', artifactsFile, '--out', outDir, '--removed-plugin'])
    expect(exitCode).toBe(1)
  })

  it('ejects artifacts from HTTP when --artifact-url is provided', async () => {
    const workDir = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cli-http-'))
    const outDir = path.join(workDir, 'client-output')

    const artifacts = strictArtifacts('/runtime')
    const server = await new Promise<{ url: string; close: () => void }>((resolve) => {
      const http = require('node:http')
      const srv = http.createServer((_req: any, res: any) => {
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify(artifacts))
      })
      srv.listen(0, '127.0.0.1', () => {
        const { port } = srv.address()
        resolve({ url: `http://127.0.0.1:${port}`, close: () => srv.close() })
      })
    })

    const exitCode = await main([
      'eject',
      '--out',
      outDir,
      '--artifact-url',
      `${server.url}/_stackemic/artifacts`,
    ])
    server.close()

    expect(exitCode).toBe(0)
    const artifactsPath = path.join(outDir, 'stackemic.artifacts.json')
    const bundle = JSON.parse(await fs.readFile(artifactsPath, 'utf8'))
    expect(bundle.version).toBe(3)
    expect(bundle.base_url).toBe('/runtime')
  })
})
