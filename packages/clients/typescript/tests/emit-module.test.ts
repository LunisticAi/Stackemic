import { execFile } from 'node:child_process'
import fs from 'node:fs/promises'
import http from 'node:http'
import type { AddressInfo } from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { promisify } from 'node:util'

import ts from 'typescript'
import { afterEach, describe, expect, it } from 'vitest'

import { main } from '../src/cli.js'
import { makeStrictArtifact } from './helpers/strict-fixture.js'

const PACKAGE_ROOT = path.resolve(__dirname, '..')
const run = promisify(execFile)

const MODEL_ID = 'demo.models:Widget'

function widgetArtifact(root: string, path_ = '/widgets/{id}') {
  return makeStrictArtifact({
    application: { id: 'demo', root },
    base_url: '/api',
    endpoints: {
      'Widget.get': {
        id: 'Widget.get',
        method: 'GET',
        path: path_,
        summary: null,
        description: null,
        tags: [],
        path_params: ['id'],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: {
          type: 'object',
          properties: { id: { type: 'integer' }, name: { type: 'string' } },
          required: ['id', 'name'],
          additionalProperties: false,
        },
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      [MODEL_ID]: {
        export_name: 'WidgetStack',
        model_name: 'Widget',
        module: 'demo.models',
        primary_model_id: MODEL_ID,
        model_ids: [MODEL_ID],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: ['Widget.get'],
        methods: {
          get: {
            endpoint_id: 'Widget.get',
            http_method: 'GET',
            path: path_,
            path_params: ['id'],
            query_params: [],
            has_body: false,
          },
        },
      },
    },
    exports: { WidgetStack: MODEL_ID },
    models: { [MODEL_ID]: { module: 'demo.models', name: 'Widget' } },
  } as never)
}

const temporary: string[] = []

async function workspace(prefix: string): Promise<string> {
  const directory = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), prefix)))
  temporary.push(directory)
  return directory
}

afterEach(async () => {
  await Promise.all(temporary.splice(0).map((dir) => fs.rm(dir, { recursive: true, force: true })))
})

/** A consumer project that installs this package the way npm links a local dependency. */
async function consumerProject(packageType: 'commonjs' | 'module'): Promise<string> {
  const root = await workspace('stackemic-consumer-')
  await fs.mkdir(path.join(root, 'node_modules', '@lunisticai'), { recursive: true })
  await fs.symlink(PACKAGE_ROOT, path.join(root, 'node_modules', '@lunisticai', 'stackemic'), 'dir')
  await fs.writeFile(
    path.join(root, 'package.json'),
    JSON.stringify({ name: 'consumer', private: true, type: packageType }),
  )
  const artifactsFile = path.join(root, 'artifacts.json')
  await fs.writeFile(artifactsFile, JSON.stringify(widgetArtifact(path.join(root, 'backend'))))
  return root
}

async function syncInto(root: string, format: 'esm' | 'cjs'): Promise<void> {
  const exitCode = await main([
    'sync',
    '--artifacts-file',
    path.join(root, 'artifacts.json'),
    '--out',
    path.join(root, 'generated'),
    '--emit-module',
    format,
  ])
  expect(exitCode).toBe(0)
}

function compile(root: string, file: string, source: string, options: ts.CompilerOptions): string {
  const consumer = path.join(root, file)
  ts.sys.writeFile(consumer, source)
  const program = ts.createProgram({
    rootNames: [consumer],
    options: {
      strict: true,
      noEmit: true,
      skipLibCheck: false,
      target: ts.ScriptTarget.ES2022,
      lib: ['lib.es2022.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
      types: [],
      ...options,
    },
  })
  return ts
    .getPreEmitDiagnostics(program)
    .map((diagnostic) => ts.flattenDiagnosticMessageText(diagnostic.messageText, '\n'))
    .join('\n')
}

const COMMONJS_OPTIONS: ts.CompilerOptions = {
  module: ts.ModuleKind.CommonJS,
  moduleResolution: ts.ModuleResolutionKind.Node10,
  esModuleInterop: true,
  ignoreDeprecations: '6.0',
}

const NODENEXT_OPTIONS: ts.CompilerOptions = {
  module: ts.ModuleKind.NodeNext,
  moduleResolution: ts.ModuleResolutionKind.NodeNext,
}

describe('stackemic-client sync --emit-module', () => {
  it('types a CommonJS consumer with node10 resolution and rejects a wrong argument', async () => {
    const root = await consumerProject('commonjs')
    await syncInto(root, 'cjs')

    const typed = compile(
      root,
      'consumer.ts',
      `import stackemic, { WidgetStack, createStackemic } from './generated/client.cjs'
export async function load(): Promise<string> {
  const configured = createStackemic({ baseUrl: 'http://127.0.0.1:1' })
  const widget: { id: number; name: string } = await configured.WidgetStack.get({ id: 1 })
  await WidgetStack.get({ id: 2 })
  await stackemic.WidgetStack.get({ id: 3 })
  return widget.name
}
`,
      COMMONJS_OPTIONS,
    )
    expect(typed).toBe('')

    const wrong = compile(
      root,
      'wrong.ts',
      `import { WidgetStack } from './generated/client.cjs'
export const missing = WidgetStack.get({})
export const typed: Promise<number> = WidgetStack.get({ id: 1 })
`,
      COMMONJS_OPTIONS,
    )
    expect(wrong).toMatch(/Property 'id' is missing/)
    expect(wrong).toMatch(/not assignable to type 'Promise<number>'/)
  }, 60_000)

  it('types an ECMAScript module consumer with nodenext resolution and rejects a wrong argument', async () => {
    const root = await consumerProject('module')
    await syncInto(root, 'esm')

    const typed = compile(
      root,
      'consumer.ts',
      `import stackemic, { WidgetStack, createStackemic } from './generated/client.mjs'
const configured = createStackemic({ baseUrl: 'http://127.0.0.1:1' })
export const widget: Promise<{ id: number; name: string }> = configured.WidgetStack.get({ id: 1 })
export const viaExport = WidgetStack.get({ id: 2 })
export const viaDefault = stackemic.WidgetStack.get({ id: 3 })
`,
      NODENEXT_OPTIONS,
    )
    expect(typed).toBe('')

    const wrong = compile(
      root,
      'wrong.ts',
      `import { WidgetStack } from './generated/client.mjs'
export const missing = WidgetStack.get({})
export const typed: Promise<number> = WidgetStack.get({ id: 1 })
`,
      NODENEXT_OPTIONS,
    )
    expect(wrong).toMatch(/Property 'id' is missing/)
    expect(wrong).toMatch(/not assignable to type 'Promise<number>'/)
  }, 60_000)

  it.each(['cjs', 'esm'] as const)('calls an endpoint at run time in Node without Vite (%s)', async (format) => {
    const root = await consumerProject(format === 'cjs' ? 'commonjs' : 'module')
    await syncInto(root, format)
    const requests: string[] = []
    const server = http.createServer((request, response) => {
      requests.push(`${request.method} ${request.url}`)
      response.writeHead(200, { 'content-type': 'application/json' })
      response.end(JSON.stringify({ id: 7, name: 'gear' }))
    })
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
    const { port } = server.address() as AddressInfo
    const loader = format === 'cjs'
      ? `const generated = require('./generated/client.cjs')`
      : `const generated = await import('./generated/client.mjs')`
    const script = `${loader}
const client = generated.createStackemic({ baseUrl: 'http://127.0.0.1:${port}/api' })
client.WidgetStack.get({ id: 7 }).then((widget) => console.log(JSON.stringify(widget)))
`
    const entry = path.join(root, format === 'cjs' ? 'run.cjs' : 'run.mjs')
    await fs.writeFile(entry, script)
    try {
      const { stdout } = await run(process.execPath, [entry], { cwd: root })
      expect(JSON.parse(stdout.trim())).toEqual({ id: 7, name: 'gear' })
    } finally {
      server.close()
    }
    expect(requests).toEqual(['GET /api/widgets/7'])
  }, 60_000)

  it('removes the module files of the format it no longer emits', async () => {
    const root = await consumerProject('commonjs')
    await syncInto(root, 'cjs')
    await syncInto(root, 'esm')

    const files = (await fs.readdir(path.join(root, 'generated'))).sort()
    expect(files).toEqual([
      'client.d.mts',
      'client.mjs',
      'stackemic.artifacts.json',
      'stackemic.d.ts',
    ])
  })

  it('rejects an unknown module format', async () => {
    const root = await consumerProject('commonjs')
    const exitCode = await main([
      'sync',
      '--artifacts-file',
      path.join(root, 'artifacts.json'),
      '--out',
      path.join(root, 'generated'),
      '--emit-module',
      'umd',
    ])
    expect(exitCode).toBe(1)
    await expect(fs.stat(path.join(root, 'generated'))).rejects.toThrow()
  })
})

describe('stackemic-client sync --check', () => {
  async function project(
    generation: { generated_at: string; etag: string } = { generated_at: '2026-01-01T00:00:00Z', etag: 'cache' },
  ): Promise<{ root: string; args: string[] }> {
    const root = await workspace('stackemic-check-')
    const artifactsFile = path.join(root, 'artifacts.json')
    await fs.writeFile(
      artifactsFile,
      JSON.stringify({ ...widgetArtifact(path.join(root, 'backend')), ...generation }),
    )
    const args = ['--artifacts-file', artifactsFile, '--out', path.join(root, 'generated'), '--emit-module', 'cjs']
    expect(await main(['sync', ...args])).toBe(0)
    return { root, args }
  }

  async function snapshot(directory: string): Promise<Record<string, string>> {
    const names = (await fs.readdir(directory)).sort()
    return Object.fromEntries(
      await Promise.all(names.map(async (name) => [name, await fs.readFile(path.join(directory, name), 'utf8')])),
    )
  }

  it('exits 0 when the generated files match the artifacts', async () => {
    const { args } = await project()

    expect(await main(['sync', ...args, '--check'])).toBe(0)
  })

  it('exits 1, names the drifted files, and writes nothing when an endpoint changes', async () => {
    const { root, args } = await project()
    const before = await snapshot(path.join(root, 'generated'))
    await fs.writeFile(
      path.join(root, 'artifacts.json'),
      JSON.stringify(widgetArtifact(path.join(root, 'backend'), '/gadgets/{id}')),
    )
    const messages: string[] = []
    const log = console.log
    console.log = (...values: unknown[]) => messages.push(values.join(' '))
    try {
      expect(await main(['sync', ...args, '--check'])).toBe(1)
    } finally {
      console.log = log
    }

    expect(messages.join('\n')).toContain(
      'stackemic.artifacts.json, stackemic.d.ts, client.cjs, client.d.cts',
    )
    expect(await snapshot(path.join(root, 'generated'))).toEqual(before)
  })

  it('reports a missing output directory as drift', async () => {
    const root = await workspace('stackemic-check-missing-')
    const artifactsFile = path.join(root, 'artifacts.json')
    await fs.writeFile(artifactsFile, JSON.stringify(widgetArtifact(path.join(root, 'backend'))))

    expect(
      await main(['sync', '--artifacts-file', artifactsFile, '--out', path.join(root, 'generated'), '--check']),
    ).toBe(1)
    await expect(fs.stat(path.join(root, 'generated'))).rejects.toThrow()
  })

  it('refuses --check in watch mode', async () => {
    const { args } = await project()

    expect(await main(['dev', ...args, '--check'])).toBe(1)
  })

  it('writes byte-identical output for two checkouts in different directories', async () => {
    const first = await project()
    const second = await project()

    expect(first.root).not.toBe(second.root)
    const firstFiles = await snapshot(path.join(first.root, 'generated'))
    expect(await snapshot(path.join(second.root, 'generated'))).toEqual(firstFiles)
    expect(JSON.parse(firstFiles['stackemic.artifacts.json']).application.root).toBe('../backend')
    expect(Object.values(firstFiles).join('\n')).not.toContain(first.root)
  })

  it('writes byte-identical output for two fresh cache generations', async () => {
    const first = await project({ generated_at: '2026-10-17T08:00:00Z', etag: 'first-cache' })
    const second = await project({ generated_at: '2026-10-17T09:00:00Z', etag: 'second-cache' })

    const firstFiles = await snapshot(path.join(first.root, 'generated'))
    expect(await snapshot(path.join(second.root, 'generated'))).toEqual(firstFiles)
    const committed = Object.values(firstFiles).join('\n')
    expect(committed).not.toContain('generated_at')
    expect(committed).not.toContain('"etag"')
    expect(committed).not.toContain('first-cache')
  })

  it('exits 0 when another fresh cache generation checks the committed output', async () => {
    const { root, args } = await project({ generated_at: '2026-10-17T08:00:00Z', etag: 'first-cache' })
    await fs.writeFile(
      path.join(root, 'artifacts.json'),
      JSON.stringify({
        ...widgetArtifact(path.join(root, 'backend')),
        generated_at: '2026-10-17T09:00:00Z',
        etag: 'second-cache',
      }),
    )

    expect(await main(['sync', ...args, '--check'])).toBe(0)
  })

  it('ignores generation metadata of preserved applications', async () => {
    async function preservedProject(generatedAt: string, etag: string) {
      const root = await workspace('stackemic-check-preserved-')
      const child = {
        ...widgetArtifact(path.join(root, 'billing')),
        application: { id: 'billing', root: path.join(root, 'billing') },
        base_url: '/billing',
        generated_at: generatedAt,
        etag,
      }
      const artifacts = {
        ...widgetArtifact(path.join(root, 'backend')),
        generated_at: generatedAt,
        etag,
        applications: {
          billing: {
            mode: 'preserve',
            mount_path: '/billing',
            project_key: 'billing',
            source_project_key: 'billing',
            artifacts: child,
          },
        },
      }
      const artifactsFile = path.join(root, 'artifacts.json')
      await fs.writeFile(artifactsFile, JSON.stringify(artifacts))
      const out = path.join(root, 'generated')
      expect(await main(['sync', '--artifacts-file', artifactsFile, '--out', out, '--emit-module', 'cjs'])).toBe(0)
      return snapshot(out)
    }

    const first = await preservedProject('2026-10-17T08:00:00Z', 'first-cache')
    const second = await preservedProject('2026-10-17T09:00:00Z', 'second-cache')

    expect(second).toEqual(first)
    expect(Object.values(first).join('\n')).not.toContain('generated_at')
  })
})
