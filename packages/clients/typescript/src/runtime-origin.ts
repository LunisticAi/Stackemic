import { listRuntimeRegistrations } from './cache.js'

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]'])

type RuntimeCandidate = { origin: string; lastSeenAt: number }

function loopbackOrigin(value: unknown): string | null {
  if (typeof value !== 'string') return null
  let parsed: URL
  try {
    parsed = new URL(value)
  } catch {
    return null
  }
  if (parsed.protocol !== 'http:' || !LOOPBACK_HOSTS.has(parsed.hostname)) return null
  if (parsed.pathname !== '/' || parsed.search || parsed.hash) return null
  // URL drops a default :80, so read the explicit port from the record itself.
  const port = /:(\d+)\/?$/.exec(value)?.[1]
  if (!port) return null
  return `${parsed.protocol}//${parsed.hostname}:${Number(port)}`
}

function isProcessAlive(pid: unknown): boolean {
  if (typeof pid !== 'number' || !Number.isInteger(pid) || pid <= 0) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (error: unknown) {
    return (error as NodeJS.ErrnoException).code === 'EPERM'
  }
}

/**
 * Return the loopback origin of the freshest live backend registered for a project key.
 *
 * Backends running with dev runtime tools register in the per-user runtime registry
 * (`getRuntimeRegistryDir()`). Records from exited processes, other project keys,
 * and non-loopback origins are ignored.
 */
export async function resolveLiveRuntimeOrigin(projectKey: string): Promise<string | null> {
  const key = String(projectKey || '').trim()
  if (!key) return null
  let freshest: RuntimeCandidate | null = null
  for (const { record } of await listRuntimeRegistrations()) {
    if (record.project_key !== key || !isProcessAlive(record.pid)) continue
    const origin = loopbackOrigin(record.origin)
    if (!origin) continue
    const parsedLastSeenAt = Date.parse(String(record.last_seen_at ?? ''))
    const lastSeenAt = Number.isNaN(parsedLastSeenAt) ? 0 : parsedLastSeenAt
    if (!freshest || lastSeenAt > freshest.lastSeenAt) freshest = { origin, lastSeenAt }
  }
  return freshest?.origin ?? null
}
