import fs from 'node:fs/promises'
import path from 'node:path'

import process from 'node:process'

import { readJsonFile, writeFileAtomic } from './cache.js'
import { loadStrictArtifactsFromUrl } from './artifacts.js'
import { artifactUrlForClient } from './client-url.js'
import { generateStackemicDeclarations, generateStackemicModuleDeclarations } from './declarations.js'
import { generateClientModule, type StackemicModuleFormat } from './module.js'
import { loadStrictArtifactsForProjectKey } from './project-cache.js'
import { assertStrictArtifactV3, contractArtifacts } from './strict.js'
import type { SyncOptions } from './node-types.js'
import type { StackemicClientArtifacts } from './types.js'

const DEFAULT_ARTIFACT_URL = 'http://127.0.0.1:8000/_stackemic/artifacts'

async function loadStrictFromFile(filePath: string): Promise<StackemicClientArtifacts> {
  const resolved = path.resolve(filePath)
  const payload = await readJsonFile(resolved)
  if (!payload) {
    throw new Error(`Unable to read strict artifact file: ${resolved}`)
  }
  assertStrictArtifactV3(payload)
  return payload
}

async function loadStrictFromProject(
  projectKey: string,
  client?: string,
): Promise<StackemicClientArtifacts> {
  const loaded = await loadStrictArtifactsForProjectKey(projectKey, client)
  if (!loaded) {
    throw new Error(
      `Stackemic artifacts for project "${projectKey}" were not found in the local cache. Start or refresh the backend with the same projectKey.`
    )
  }
  return loaded.payload
}

const MODULE_FILES = {
  esm: { module: 'client.mjs', declarations: 'client.d.mts' },
  cjs: { module: 'client.cjs', declarations: 'client.d.cts' },
} as const

/**
 * Replace each absolute application root with a POSIX path relative to the output
 * directory, so generated files are identical on every checkout of one repository.
 */
export function portableArtifacts(
  artifacts: StackemicClientArtifacts,
  outDir: string,
): StackemicClientArtifacts {
  const root = artifacts.application.root
  const relative = path.isAbsolute(root) ? path.relative(outDir, root) : root
  const portableRoot = path.isAbsolute(relative)
    ? root
    : relative.split(path.sep).join('/') || '.'
  const applications = Object.fromEntries(
    Object.entries(artifacts.applications).map(([name, application]) => [
      name,
      application.artifacts
        ? { ...application, artifacts: portableArtifacts(application.artifacts, outDir) }
        : application,
    ]),
  )
  return {
    ...artifacts,
    application: { ...artifacts.application, root: portableRoot },
    applications,
  }
}

/** Every file that sync owns in the output directory, mapped to its expected content. */
function plannedFiles(
  artifacts: StackemicClientArtifacts,
  options: SyncOptions,
): Map<string, string | null> {
  const outDir = path.resolve(options.outDir)
  const portable = portableArtifacts(contractArtifacts(artifacts), outDir)
  const files = new Map<string, string | null>([
    ['stackemic.artifacts.json', `${JSON.stringify(portable, null, 2)}\n`],
    ['stackemic.d.ts', generateStackemicDeclarations(portable, options.plugins)],
  ])
  for (const [format, names] of Object.entries(MODULE_FILES) as Array<
    [StackemicModuleFormat, (typeof MODULE_FILES)[StackemicModuleFormat]]
  >) {
    const emitted = options.emitModule === format
    files.set(names.module, emitted ? generateClientModule(portable, options.plugins, format) : null)
    files.set(
      names.declarations,
      emitted ? generateStackemicModuleDeclarations(portable, options.plugins) : null,
    )
  }
  return files
}

async function readIfExists(filePath: string): Promise<string | null> {
  try {
    return await fs.readFile(filePath, 'utf8')
  } catch (error: unknown) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

async function syncOptions(
  options: SyncOptions,
  meta?: { mode?: 'sync' | 'eject'; artifacts?: StackemicClientArtifacts },
): Promise<SyncResult> {
  const mode = meta?.mode ?? 'sync'

  const artifacts = meta?.artifacts ?? (
    options.projectKey
      ? await loadStrictFromProject(options.projectKey, options.client)
      : options.artifactsFile
      ? await loadStrictFromFile(options.artifactsFile)
      : await loadStrictArtifactsFromUrl(
        artifactUrlForClient(options.artifactUrl || DEFAULT_ARTIFACT_URL, options.client),
        { expectedSha256: options.expectedSha256 },
      )
  )

  assertStrictArtifactV3(artifacts)

  const resolvedOutDir = path.resolve(options.outDir)
  const drifted: string[] = []
  const planned = plannedFiles(artifacts, options)
  for (const [name, expected] of planned) {
    if ((await readIfExists(path.join(resolvedOutDir, name))) !== expected) {
      drifted.push(name)
    }
  }

  if (options.check) {
    console.log(
      drifted.length
        ? `[stackemic-client] generated client is out of date: ${drifted.join(', ')}`
        : '[stackemic-client] generated client is up to date'
    )
    return { changed: drifted.length > 0, drifted }
  }

  for (const name of drifted) {
    const target = path.join(resolvedOutDir, name)
    const expected = planned.get(name)
    if (expected === null || expected === undefined) {
      await fs.rm(target, { force: true })
    } else {
      await writeFileAtomic(target, expected)
    }
  }

  const changed = drifted.length > 0
  const msg = changed
    ? (mode === 'eject' ? 'ejected client written' : 'client artifacts written')
    : 'client artifacts unchanged'
  const written = [...planned].filter(([, content]) => content !== null).map(([name]) => name)
  console.log(`[stackemic-client] ${msg} in ${path.relative(process.cwd(), resolvedOutDir) || '.'}: ${written.join(', ')}`)
  return { changed, drifted }
}

/** Outcome of one sync: whether files differed and which file names differed. */
export interface SyncResult {
  changed: boolean
  drifted: string[]
}

export async function sync(
  options: SyncOptions,
  meta?: { mode?: 'sync' | 'eject'; artifacts?: StackemicClientArtifacts },
): Promise<SyncResult> {
  return syncOptions(options, meta)
}
