import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'

import { afterEach, describe, expect, it } from 'vitest'

import { generateStackemicDeclarations } from '../src/declarations.js'
import { stackemic } from '../src/plugins/vite.js'
import { assertStrictArtifactV3, contractArtifacts } from '../src/strict.js'
import { portableArtifacts, sync } from '../src/sync.js'
import { CLIENTS_META_ARTIFACTS, DEFAULT_ARTIFACT_FILE, writeClientsIndex } from './helpers/clients-index.js'

const fixturePath = path.resolve(
  process.cwd(),
  'tests/fixtures/python-root-only-artifact.json',
)

async function rootFixture(): Promise<Record<string, any>> {
  return JSON.parse(await fs.readFile(fixturePath, 'utf8'))
}

async function writeCachedProject(
  cacheRoot: string,
  projectKey: string,
  payload: Record<string, unknown>,
): Promise<string> {
  const projectDir = path.join(cacheRoot, 'projects', projectKey)
  const artifactPath = path.join(projectDir, DEFAULT_ARTIFACT_FILE)
  await fs.mkdir(projectDir, { recursive: true })
  await fs.writeFile(artifactPath, JSON.stringify(payload), 'utf8')
  await writeClientsIndex(projectDir)
  await fs.writeFile(
    path.join(projectDir, 'meta.json'),
    JSON.stringify({
      project_key: projectKey,
      updated_at: '2026-08-24T08:00:00Z',
      artifacts: CLIENTS_META_ARTIFACTS,
    }),
    'utf8',
  )
  return artifactPath
}

function mixedApplicationFixture(root: Record<string, any>): Record<string, any> {
  const preserved = structuredClone(root)
  preserved.application = {
    id: 'billing-project',
    root: '/tmp/stackemic-python-billing',
  }
  preserved.base_url = '/apps/billing'
  preserved.etag = 'billing-etag'
  return {
    ...structuredClone(root),
    applications: {
      merged: {
        mode: 'merge',
        mount_path: null,
        project_key: root.application.id,
        source_project_key: 'merged-project',
      },
      billing: {
        mode: 'preserve',
        mount_path: '/apps/billing',
        project_key: 'billing-project',
        source_project_key: 'billing-project',
        artifacts: preserved,
      },
    },
  }
}

describe('Python artifact consumer parity', () => {
  afterEach(() => {
    delete process.env.STACKEMIC_CACHE_DIR
  })

  it('accepts root-only, merged, and preserved application registries', async () => {
    const root = await rootFixture()

    expect(() => assertStrictArtifactV3(root)).not.toThrow()
    expect(() => assertStrictArtifactV3(mixedApplicationFixture(root))).not.toThrow()
  })

  it('feeds one root-only Python artifact to strict validation, sync, Vite, and declarations', async () => {
    const artifact = await rootFixture()
    const tempRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-consumer-parity-'))
    const outputDir = path.join(tempRoot, 'generated')
    const cacheRoot = path.join(tempRoot, 'cache')
    process.env.STACKEMIC_CACHE_DIR = cacheRoot

    assertStrictArtifactV3(artifact)
    await expect(sync({ artifactsFile: fixturePath, outDir: outputDir })).resolves.toMatchObject({ changed: true })
    await writeCachedProject(cacheRoot, artifact.application.id, artifact)

    const plugin = stackemic({ projectKey: artifact.application.id, verbose: false })
    await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).resolves.toBeUndefined()
    const virtualCode = await (plugin as any).load('/@id/virtual:stackemic')
    const declarations = generateStackemicDeclarations(artifact)
    const synced = JSON.parse(
      await fs.readFile(path.join(outputDir, 'stackemic.artifacts.json'), 'utf8'),
    )

    expect(synced).toEqual(portableArtifacts(contractArtifacts(artifact), outputDir))
    expect(synced.application.root).toBe(path.relative(outputDir, artifact.application.root))
    expect(virtualCode).toContain('"applications":{}')
    expect(declarations).toContain('readonly "applications": {}')
    expect(declarations).not.toContain('generated_at')
    expect(virtualCode).not.toContain('generated_at')
  })

  for (const invalidCase of [
    {
      name: 'missing applications',
      mutate: (artifact: Record<string, any>) => delete artifact.applications,
      message: 'Missing applications',
    },
    {
      name: 'invalid applications type',
      mutate: (artifact: Record<string, any>) => { artifact.applications = [] },
      message: 'Invalid applications: expected object',
    },
  ]) {
    it(`rejects ${invalidCase.name} identically in strict, sync, and Vite paths`, async () => {
      const artifact = await rootFixture()
      invalidCase.mutate(artifact)
      const tempRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'stackemic-invalid-parity-'))
      const artifactFile = path.join(tempRoot, 'invalid.json')
      const outputDir = path.join(tempRoot, 'generated')
      const cacheRoot = path.join(tempRoot, 'cache')
      await fs.writeFile(artifactFile, JSON.stringify(artifact), 'utf8')
      process.env.STACKEMIC_CACHE_DIR = cacheRoot

      expect(() => assertStrictArtifactV3(artifact)).toThrow(invalidCase.message)
      await expect(sync({ artifactsFile: artifactFile, outDir: outputDir })).rejects.toThrow(
        invalidCase.message,
      )
      const cachedPath = await writeCachedProject(
        cacheRoot,
        artifact.application.id,
        artifact,
      )
      const plugin = stackemic({
        projectKey: artifact.application.id,
        verbose: false,
        startupMaxWaitMs: 0,
      })

      await expect((plugin as any).config({}, { command: 'build', mode: 'production' })).rejects.toThrow(
        new RegExp(
          `Invalid Stackemic artifacts for projectKey "${artifact.application.id}", client "default" at `
          + `"${cachedPath.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}" `
          + `\\(cache root ".*cache", sha256 "[a-f0-9]{64}"\\): ${invalidCase.message}`,
        ),
      )
    })
  }
})
