import type { IncomingHttpHeaders } from 'node:http'

const LOOPBACK_HOSTNAMES = new Set(['localhost', '127.0.0.1', '[::1]'])

function hostnameOf(host: string): string | null {
  try {
    return new URL(`http://${host}`).hostname.toLowerCase()
  } catch {
    return null
  }
}

// Accepts loopback Host names, plus any extra names the caller binds explicitly.
// A present Origin must name the same host as the Host header.
export function isAllowedRequest(headers: IncomingHttpHeaders, extraHosts: readonly string[] = []): boolean {
  const host = typeof headers.host === 'string' ? headers.host.trim().toLowerCase() : ''
  const hostname = host ? hostnameOf(host) : null
  if (!hostname) return false
  const allowedHostnames = new Set([...LOOPBACK_HOSTNAMES, ...extraHosts.map((name) => hostnameOf(name) ?? '')])
  if (!allowedHostnames.has(hostname)) return false

  const origin = headers.origin
  if (origin === undefined) return true
  if (typeof origin !== 'string') return false
  try {
    return new URL(origin).host === host
  } catch {
    return false
  }
}
