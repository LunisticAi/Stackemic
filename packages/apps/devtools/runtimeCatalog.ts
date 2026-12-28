import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import process from 'node:process'

import { listProjects, listRuntimeRegistrations, type CachedProject } from '@stackemic/typescript/node'

import { assertDevtoolsViewV5, type DevtoolsViewV5 } from './src/devtoolsView.js'

export const CACHED_INSTANCE_PREFIX = 'cache:'
export const CACHED_VIEW_FILENAME = 'devtools_view.json'

export type ProjectSource = 'live' | 'cache'

export type LiveProjectEntry = {
  source: 'live'
  project_key: string
  instance_id: string
  app_name: string
  display_name: string
  last_seen_at: string
  artifacts_etag: string | null
  artifacts_updated_at: string | null
  origin: string
}

type RuntimeRegistration = {
  version?: unknown
  instance_id?: unknown
  project_key?: unknown
  app_name?: unknown
  project_root?: unknown
  origin?: unknown
  pid?: unknown
  last_seen_at?: unknown
  artifacts_etag?: unknown
  artifacts_updated_at?: unknown
}

export type CachedProjectEntry = {
  source: 'cache'
  project_key: string
  instance_id: string
  app_name: string
  display_name: string
  last_seen_at: string
  artifacts_etag: string
  artifacts_updated_at: string
  view_path: string
}

export type ProjectEntry = LiveProjectEntry | CachedProjectEntry

type CandidateEntry = LiveProjectEntry & {
  registrationPath: string
}

const LOOPBACK_ORIGINS = new Set(['127.0.0.1', 'localhost', '::1'])
const DISCOVERY_CACHE_TTL_MS = 4000
const RUNTIME_PROBE_TIMEOUT_MS = 1500

let discoveryCache: { expiresAt: number; projects: LiveProjectEntry[] } | null = null
let discoveryPending: Promise<LiveProjectEntry[]> | null = null
let cachedDiscoveryCache: { expiresAt: number; projects: CachedProjectEntry[] } | null = null
let cachedDiscoveryPending: Promise<CachedProjectEntry[]> | null = null

export function computeEtag(payload: unknown): string {
  const hash = createHash('sha256').update(JSON.stringify(payload)).digest('hex')
  return `"${hash}"`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isSupportedOrigin(origin: string): boolean {
  try {
    const parsed = new URL(origin)
    if (parsed.protocol !== 'http:') return false
    if (parsed.pathname !== '' && parsed.pathname !== '/') return false
    if (!LOOPBACK_ORIGINS.has(parsed.hostname)) return false
    return Number.isFinite(Number(parsed.port))
  } catch {
    return false
  }
}

function asString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' ? value : null
}

function isRuntimeProcessAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (error: unknown) {
    const code = typeof error === 'object' && error !== null ? (error as { code?: unknown }).code : null
    return code === 'EPERM'
  }
}

function cloneProject(project: LiveProjectEntry): LiveProjectEntry {
  return {
    source: 'live',
    project_key: project.project_key,
    instance_id: project.instance_id,
    app_name: project.app_name,
    display_name: project.display_name,
    last_seen_at: project.last_seen_at,
    artifacts_etag: project.artifacts_etag,
    artifacts_updated_at: project.artifacts_updated_at,
    origin: project.origin,
  }
}

function cloneProjects(projects: LiveProjectEntry[]): LiveProjectEntry[] {
  return projects.map((project) => cloneProject(project))
}

async function deleteRuntimeRegistration(instancePath: string): Promise<void> {
  await fs.unlink(instancePath).catch(() => undefined)
}

function buildDisplayName(projectRoot: string, appName: string): string {
  const normalizedRoot = path.resolve(projectRoot)
  const basename = path.basename(normalizedRoot)
  return basename || appName
}

// Reads and probes never delete a registration. Only pruneRuntimeRegistrations() deletes, so a
// slow probe or a GET request never removes a runtime record.
export async function probeRuntime(
  entry: CandidateEntry,
  options: { pruneOnFailure?: boolean } = {},
): Promise<LiveProjectEntry | null> {
  const prune = options.pruneOnFailure ?? false
  const reject = async (): Promise<null> => {
    if (prune) await deleteRuntimeRegistration(entry.registrationPath)
    return null
  }
  if (!isSupportedOrigin(entry.origin)) return reject()

  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), RUNTIME_PROBE_TIMEOUT_MS)
  try {
    const response = await fetch(`${entry.origin}/_stackemic/runtime?probe=1`, {
      method: 'GET',
      headers: { 'cache-control': 'no-cache' },
      signal: controller.signal,
    })
    if (!response.ok) return await reject()
    const payload = await response.json()
    const runtimeInstanceId = isRecord(payload) ? asString(payload.instance_id) : null
    const runtimeProjectKey = isRecord(payload) ? asString(payload.project_key) : null
    if (runtimeInstanceId !== entry.instance_id || runtimeProjectKey !== entry.project_key) {
      return await reject()
    }
  } catch {
    return await reject()
  } finally {
    clearTimeout(timeout)
  }

  return {
    source: 'live',
    project_key: entry.project_key,
    instance_id: entry.instance_id,
    app_name: entry.app_name,
    display_name: entry.display_name,
    last_seen_at: entry.last_seen_at,
    artifacts_etag: entry.artifacts_etag,
    artifacts_updated_at: entry.artifacts_updated_at,
    origin: entry.origin,
  }
}

function selectLatestProjects(projects: LiveProjectEntry[]): LiveProjectEntry[] {
  const latestByProjectKey = new Map<string, LiveProjectEntry>()
  for (const candidate of projects) {
    const existing = latestByProjectKey.get(candidate.project_key)
    if (!existing || candidate.last_seen_at >= existing.last_seen_at) {
      latestByProjectKey.set(candidate.project_key, candidate)
    }
  }
  return [...latestByProjectKey.values()].sort((a, b) => b.last_seen_at.localeCompare(a.last_seen_at))
}

type RuntimeRegistrationScan = { candidates: CandidateEntry[]; rejected: string[] }

async function scanRuntimeRegistrations(): Promise<RuntimeRegistrationScan> {
  const candidates: CandidateEntry[] = []
  const rejected: string[] = []

  for (const { path: registrationPath, record } of await listRuntimeRegistrations()) {
    const registration = record as RuntimeRegistration | null
    if (!isRecord(registration)) {
      rejected.push(registrationPath)
      continue
    }

    const projectKey = asString(registration.project_key)
    const instanceId = asString(registration.instance_id)
    const appName = asString(registration.app_name)
    const projectRoot = asString(registration.project_root)
    const origin = asString(registration.origin)
    const lastSeenAt = asString(registration.last_seen_at)
    const artifactsEtag = asString(registration.artifacts_etag)
    const artifactsUpdatedAt = asString(registration.artifacts_updated_at)
    const pid = asNumber(registration.pid)
    if (!projectKey || !instanceId || !appName || !projectRoot || !origin || !lastSeenAt || !pid) {
      rejected.push(registrationPath)
      continue
    }
    if (!isRuntimeProcessAlive(pid) || !isSupportedOrigin(origin)) {
      rejected.push(registrationPath)
      continue
    }

    candidates.push({
      source: 'live',
      project_key: projectKey,
      instance_id: instanceId,
      app_name: appName,
      display_name: buildDisplayName(projectRoot, appName),
      last_seen_at: lastSeenAt,
      artifacts_etag: artifactsEtag,
      artifacts_updated_at: artifactsUpdatedAt,
      origin,
      registrationPath,
    })
  }

  return { candidates, rejected }
}

async function discoverRuntimeCandidatesUncached(): Promise<CandidateEntry[]> {
  return (await scanRuntimeRegistrations()).candidates
}

// Deletes every registration that is malformed, dead, non-loopback, or unreachable.
// Returns the number of deleted registrations.
export async function pruneRuntimeRegistrations(): Promise<number> {
  const { candidates, rejected } = await scanRuntimeRegistrations()
  await Promise.all(rejected.map((registrationPath) => deleteRuntimeRegistration(registrationPath)))
  const probed = await Promise.all(
    candidates.map((candidate) => probeRuntime(candidate, { pruneOnFailure: true })),
  )
  clearProjectsDiscoveryCache()
  return rejected.length + probed.filter((project) => project === null).length
}

async function discoverLiveProjectsUncached(): Promise<LiveProjectEntry[]> {
  const candidates = await discoverRuntimeCandidatesUncached()
  const probed = await Promise.all(
    candidates.map((candidate) => probeRuntime(candidate, { pruneOnFailure: false })),
  )
  return selectLatestProjects(probed.filter((project): project is LiveProjectEntry => project !== null))
}

export async function discoverLiveProjects(options?: { force?: boolean }): Promise<LiveProjectEntry[]> {
  const forceRefresh = Boolean(options?.force)
  const now = Date.now()
  if (!forceRefresh && discoveryCache && discoveryCache.expiresAt > now) {
    return cloneProjects(discoveryCache.projects)
  }
  if (!forceRefresh && discoveryPending) {
    const projects = await discoveryPending
    return cloneProjects(projects)
  }

  discoveryPending = discoverLiveProjectsUncached()
  try {
    const projects = await discoveryPending
    discoveryCache = { expiresAt: Date.now() + DISCOVERY_CACHE_TTL_MS, projects: cloneProjects(projects) }
    return cloneProjects(projects)
  } finally {
    discoveryPending = null
  }
}

function selectRequestedProject(
  projects: LiveProjectEntry[],
  instanceId: string,
  projectKey?: string | null,
): LiveProjectEntry | null {
  const exact = projects.find((project) => project.instance_id === instanceId) ?? null
  if (exact) return exact
  if (!projectKey) return null
  return projects.find((project) => project.project_key === projectKey) ?? null
}

export async function resolveLiveProject(
  instanceId: string,
  options?: { projectKey?: string | null },
): Promise<LiveProjectEntry | null> {
  const projectKey = asString(options?.projectKey)
  const projects = await discoverLiveProjects()
  const selected = selectRequestedProject(projects, instanceId, projectKey)
  let target: LiveProjectEntry | null = selected
  if (!target) {
    const refreshed = await discoverLiveProjects({ force: true })
    target = selectRequestedProject(refreshed, instanceId, projectKey)
  }
  if (!target) {
    return null
  }

  const candidates = await discoverRuntimeCandidatesUncached()
  const candidate = candidates.find((entry) => entry.instance_id === target.instance_id) ?? null
  if (!candidate) {
    return null
  }
  const live = await probeRuntime(candidate)
  if (!live) {
    if (discoveryCache) {
      discoveryCache = {
        expiresAt: discoveryCache.expiresAt,
        projects: discoveryCache.projects.filter((project) => project.instance_id !== target.instance_id),
      }
    }
    return null
  }
  if (discoveryCache) {
    const remaining = discoveryCache.projects.filter((project) => project.instance_id !== target.instance_id)
    discoveryCache = {
      expiresAt: discoveryCache.expiresAt,
      projects: [live, ...remaining].sort((a, b) => b.last_seen_at.localeCompare(a.last_seen_at)),
    }
  }
  return live
}

export async function loadCachedView(viewPath: string): Promise<{ payload: DevtoolsViewV5; etag: string }> {
  const raw: unknown = JSON.parse(await fs.readFile(viewPath, 'utf8'))
  assertDevtoolsViewV5(raw)
  return { payload: raw, etag: computeEtag(raw) }
}

function computeCachedViewEtag(writtenAt: string, stats: { mtimeMs: number; size: number }): string {
  return computeEtag({ written_at: writtenAt, mtime_ms: stats.mtimeMs, size: stats.size })
}

type DescribedCachedProject = { entry: CachedProjectEntry; projectRoot: string }

function selectNewestPerProjectRoot(described: DescribedCachedProject[]): CachedProjectEntry[] {
  const newestByRoot = new Map<string, DescribedCachedProject>()
  for (const candidate of described) {
    const existing = newestByRoot.get(candidate.projectRoot)
    if (!existing || candidate.entry.last_seen_at.localeCompare(existing.entry.last_seen_at) > 0) {
      newestByRoot.set(candidate.projectRoot, candidate)
    }
  }
  return [...newestByRoot.values()].map((candidate) => candidate.entry)
}

async function describeCachedProject(project: CachedProject): Promise<DescribedCachedProject | null> {
  const projectKey = asString(project.meta.project_key)
  const projectRoot = asString(project.meta.project_root)
  if (!projectKey || !projectRoot) return null
  const artifact: unknown = isRecord(project.meta.artifacts) ? project.meta.artifacts.devtools_view : null
  const artifactPath = isRecord(artifact) ? asString(artifact.path) : null
  if (!artifactPath) return null
  const viewPath = path.resolve(project.directory, artifactPath)
  try {
    await fs.access(projectRoot)
  } catch {
    return null
  }
  let stats: { mtimeMs: number; size: number }
  try {
    stats = await fs.stat(viewPath)
  } catch {
    return null
  }
  const writtenAt =
    (isRecord(artifact) ? asString(artifact.written_at) : null) ??
    asString(project.meta.updated_at) ??
    new Date(stats.mtimeMs).toISOString()
  return {
    projectRoot: path.resolve(projectRoot),
    entry: {
      source: 'cache',
      project_key: projectKey,
      instance_id: `${CACHED_INSTANCE_PREFIX}${projectKey}`,
      app_name: projectKey,
      display_name: buildDisplayName(projectRoot, projectKey),
      last_seen_at: writtenAt,
      artifacts_etag: computeCachedViewEtag(writtenAt, stats),
      artifacts_updated_at: writtenAt,
      view_path: viewPath,
    },
  }
}

async function discoverCachedProjectsUncached(): Promise<CachedProjectEntry[]> {
  const projects = await listProjects()
  const described = await Promise.all(projects.map((project) => describeCachedProject(project)))
  const entries = selectNewestPerProjectRoot(
    described.filter((candidate): candidate is DescribedCachedProject => candidate !== null),
  )
  return entries.sort((a, b) => b.last_seen_at.localeCompare(a.last_seen_at))
}

export async function discoverCachedProjects(options?: { force?: boolean }): Promise<CachedProjectEntry[]> {
  const forceRefresh = Boolean(options?.force)
  const now = Date.now()
  if (!forceRefresh && cachedDiscoveryCache && cachedDiscoveryCache.expiresAt > now) {
    return cachedDiscoveryCache.projects.map((project) => ({ ...project }))
  }
  if (!forceRefresh && cachedDiscoveryPending) {
    const projects = await cachedDiscoveryPending
    return projects.map((project) => ({ ...project }))
  }
  cachedDiscoveryPending = discoverCachedProjectsUncached()
  try {
    const projects = await cachedDiscoveryPending
    cachedDiscoveryCache = { expiresAt: Date.now() + DISCOVERY_CACHE_TTL_MS, projects }
    return projects.map((project) => ({ ...project }))
  } finally {
    cachedDiscoveryPending = null
  }
}

export async function discoverProjects(options?: { force?: boolean }): Promise<ProjectEntry[]> {
  const [live, cached] = await Promise.all([discoverLiveProjects(options), discoverCachedProjects(options)])
  const liveKeys = new Set(live.map((project) => project.project_key))
  return [...live, ...cached.filter((project) => !liveKeys.has(project.project_key))]
}

export async function resolveCachedProject(instanceId: string): Promise<CachedProjectEntry | null> {
  if (!instanceId.startsWith(CACHED_INSTANCE_PREFIX)) return null
  const match = (projects: CachedProjectEntry[]) =>
    projects.find((project) => project.instance_id === instanceId) ?? null
  const selected = match(await discoverCachedProjects())
  if (selected) return selected
  return match(await discoverCachedProjects({ force: true }))
}

export function clearProjectsDiscoveryCache(): void {
  discoveryCache = null
  discoveryPending = null
  cachedDiscoveryCache = null
  cachedDiscoveryPending = null
}
