import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { afterEach, describe, expect, it, vi } from 'vitest'
import ts from 'typescript'

import { CLIENTS_META_ARTIFACTS, DEFAULT_ARTIFACT_FILE, writeClientsIndex } from './helpers/clients-index.js'

function extractArtifacts(content: string): Record<string, any> | null {
  const marker = 'const __stackemicArtifacts = '
  const idx = content.indexOf(marker)
  if (idx === -1) return null
  const start = content.indexOf('{', idx)
  if (start === -1) return null
  let depth = 0
  let end = start
  for (; end < content.length; end += 1) {
    const ch = content[end]
    if (ch === '{') depth += 1
    else if (ch === '}') {
      depth -= 1
      if (depth === 0) break
    }
  }
  if (depth !== 0) return null
  try {
    return JSON.parse(content.slice(start, end + 1))
  } catch {
    return null
  }
}

function strictArtifact() {
  return {
    version: 3,
    generated_at: new Date().toISOString(),
    application: { id: 'test-app', root: '/tmp/test-app' },
    applications: {},
    base_url: '/api',
    endpoints: {
      'ChatOps.run': {
        id: 'ChatOps.run',
        method: 'POST',
        path: '/api/chatops/run',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: true,
        request_schema: { type: 'object', properties: { prompt: { type: 'string' } }, required: ['prompt'] },
        response_schema: null,
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      'demo:ChatOps': {
        export_name: 'ChatOps',
        model_name: 'ChatOps',
        module: 'demo',
        primary_model_id: 'demo:ChatOps',
        model_ids: ['demo:ChatOps'],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: ['ChatOps.run'],
        methods: {
          run: {
            endpoint_id: 'ChatOps.run',
            http_method: 'POST',
            path: '/api/chatops/run',
            path_params: [],
            query_params: [],
            has_body: true,
          },
        },
      },
    },
    exports: {
      ChatOps: 'demo:ChatOps',
    },
    models: {
      'demo:ChatOps': { name: 'ChatOps', module: 'demo' },
    },
    schemas: {},
  }
}

async function writeProject(root: string, projectKey: string, payload: Record<string, unknown>) {
  const projectDir = path.join(root, 'projects', projectKey)
  await fs.mkdir(projectDir, { recursive: true })
  await fs.writeFile(path.join(projectDir, DEFAULT_ARTIFACT_FILE), JSON.stringify(payload), 'utf8')
  await writeClientsIndex(projectDir)
  await fs.writeFile(
    path.join(projectDir, 'meta.json'),
    JSON.stringify({
      project_key: projectKey,
      updated_at: '2026-04-15T10:00:00Z',
      artifacts: CLIENTS_META_ARTIFACTS,
    }),
    'utf8'
  )
}

describe('End-to-End: project-key cache virtual module', () => {
  afterEach(() => {
    delete process.env.STACKEMIC_CACHE_DIR
    vi.resetModules()
  })

  it('generates a valid virtual module from real cache artifacts', async () => {
    const cacheRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-'))
    process.env.STACKEMIC_CACHE_DIR = cacheRoot
    await writeProject(cacheRoot, 'demo', strictArtifact())

    const { stackemic } = await import('../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo' })
    await (plugin as any).config({}, { command: 'build', mode: 'production' })
    const content = await (plugin as any).load('/@id/virtual:stackemic')

    expect(content).toContain(
      "import { createStackemicClient } from '@lunisticai/stackemic/browser'"
    )
    expect(content).toContain('export function createStackemic(options = {})')
    expect(content).toContain('export const stackemic = createStackemic()')
    expect(content).not.toContain('export const sync')
    expect(content).toContain('export const ChatOps = stackemic.stacks["demo:ChatOps"]')

    const artifacts = extractArtifacts(content)
    expect(artifacts).toBeDefined()
    expect(artifacts!.base_url).toBe('/api')
    expect(artifacts!.endpoints['ChatOps.run']).toBeDefined()

    const { diagnostics } = ts.transpileModule(content, {
      compilerOptions: {
        module: ts.ModuleKind.ESNext,
        target: ts.ScriptTarget.ES2020,
      },
      fileName: 'virtual-stackemic.ts',
    })
    expect(diagnostics && diagnostics.length).toBeFalsy()
  })

  it('fails when the real cache payload is malformed', async () => {
    const cacheRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-cache-'))
    process.env.STACKEMIC_CACHE_DIR = cacheRoot
    await writeProject(cacheRoot, 'demo', {
      version: 3,
      generated_at: new Date().toISOString(),
      application: { id: 'test-app', root: '/tmp/test-app' },
      applications: {},
      base_url: '/api',
    })

    const { stackemic } = await import('../src/plugins/vite.js')
    const plugin = stackemic({ projectKey: 'demo', startupMaxWaitMs: 0 })

    await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).rejects.toThrow(
      new RegExp(
        `Invalid Stackemic artifacts for projectKey "demo", client "default" at ".*stackemic\\.artifacts\\.json" `
        + `\\(cache root ".*stackemic-cache-.*", sha256 "[a-f0-9]{64}"\\): Missing endpoints`
      )
    )
  })
})
