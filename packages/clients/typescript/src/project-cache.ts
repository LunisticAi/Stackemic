import { createHash } from 'node:crypto'
import path from 'node:path'

import { listProjects, loadArtifactJson, readJsonFile } from './cache.js'
import type { CachedProject } from './node-types.js'
import { assertStrictArtifactV3 } from './strict.js'
import type { StackemicClientArtifacts } from './types.js'

export interface ProjectArtifactSource {
  projectKey: string
  /** Name of the client that the artifact belongs to. */
  client: string
  artifactPath: string
  /** Directory of the project cache that holds `clients.json`. */
  projectDirectory: string
  cacheRoot: string
  sha256: string
}

export interface LoadedProjectArtifacts<TPayload = Record<string, unknown>> {
  payload: TPayload
  source: ProjectArtifactSource
}

function projectUpdatedAt(project: CachedProject): number {
  return Date.parse(project.meta.updated_at ?? '1970-01-01T00:00:00Z')
}

function cacheRootForProjectDirectory(directory: string): string {
  return path.dirname(path.dirname(path.resolve(directory)))
}

function loadedArtifacts(
  payload: Record<string, unknown>,
  source: Omit<ProjectArtifactSource, 'sha256'>,
): LoadedProjectArtifacts {
  return {
    payload,
    source: {
      ...source,
      sha256: createHash('sha256').update(JSON.stringify(payload)).digest('hex'),
    },
  }
}

/** The `clients.json` index of the project does not define the requested client. */
export class StackemicClientNotDefinedError extends Error {
  override name = 'StackemicClientNotDefinedError'
}

interface ClientsIndex {
  default: string
  clients: Record<string, string>
}

function readClientsIndex(value: Record<string, unknown>): ClientsIndex | null {
  const clients = value.clients
  if (typeof value.default !== 'string' || typeof clients !== 'object' || clients === null) {
    return null
  }
  return { default: value.default, clients: clients as Record<string, string> }
}

export async function loadArtifactsForProjectKey(
  projectKey: string,
  client?: string,
): Promise<LoadedProjectArtifacts | null> {
  const normalizedProjectKey = String(projectKey || '').trim()
  if (!normalizedProjectKey) return null

  const projects = await listProjects()
  const matches = projects
    .filter((project) => {
      const key = String(project.meta.project_key ?? '').trim()
      return key === normalizedProjectKey
    })
    .sort((a, b) => projectUpdatedAt(b) - projectUpdatedAt(a))

  for (const project of matches) {
    const rawIndex = await loadArtifactJson(project, 'clients')
    const index = rawIndex ? readClientsIndex(rawIndex) : null
    if (!index) continue
    const name = String(client ?? '').trim() || index.default
    const relativePath = index.clients[name]
    if (typeof relativePath !== 'string') {
      const defined = Object.keys(index.clients).sort().join(', ')
      throw new StackemicClientNotDefinedError(
        `Stackemic client "${name}" is not defined for projectKey "${normalizedProjectKey}". `
        + `Defined clients: ${defined}.`,
      )
    }
    const artifactPath = path.resolve(project.directory, relativePath)
    const payload = await readJsonFile(artifactPath)
    if (payload) {
      return loadedArtifacts(payload, {
        projectKey: normalizedProjectKey,
        client: name,
        artifactPath,
        projectDirectory: path.resolve(project.directory),
        cacheRoot: cacheRootForProjectDirectory(project.directory),
      })
    }
  }

  return null
}

export async function loadStrictArtifactsForProjectKey(
  projectKey: string,
  client?: string,
): Promise<LoadedProjectArtifacts<StackemicClientArtifacts> | null> {
  const loaded = await loadArtifactsForProjectKey(projectKey, client)
  if (!loaded) return null
  const payload: unknown = loaded.payload
  try {
    assertStrictArtifactV3(payload)
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error)
    const { artifactPath, cacheRoot, sha256 } = loaded.source
    const wrapped = new Error(
      `Invalid Stackemic artifacts for projectKey "${loaded.source.projectKey}", client "${loaded.source.client}" at "${artifactPath}" `
      + `(cache root "${cacheRoot}", sha256 "${sha256}"): ${detail}`,
    )
    ;(wrapped as Error & { cause?: unknown }).cause = error
    throw wrapped
  }
  return { payload, source: loaded.source }
}
