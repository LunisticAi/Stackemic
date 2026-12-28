import type { IncomingMessage, ServerResponse } from 'node:http'
import { URL } from 'node:url'

import type { Plugin } from 'vite'

import { assertDevtoolsViewV5, type DevtoolsViewV5 } from './src/devtoolsView.js'
import { isAllowedRequest } from './requestGuard.js'
import {
  CACHED_INSTANCE_PREFIX,
  computeEtag,
  discoverProjects,
  loadCachedView,
  pruneRuntimeRegistrations,
  resolveCachedProject,
  resolveLiveProject,
} from './runtimeCatalog.js'
import { DEVTOOLS_VERSION } from './src/server/version.js'

const upstreamTimeoutMs = Number(process.env.STACKEMIC_DEVTOOLS_UPSTREAM_TIMEOUT_MS || 60000)

export async function fetchDevtoolsView(origin: string): Promise<{ payload: DevtoolsViewV5; etag: string }> {
  const target = `${origin}/_stackemic/devtools/view`
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), upstreamTimeoutMs)
  try {
    const upstreamResponse = await fetch(target, {
      headers: { 'cache-control': 'no-cache' },
      signal: controller.signal,
    })
    if (!upstreamResponse.ok) {
      throw new Error(`status ${upstreamResponse.status}`)
    }
    const raw = await upstreamResponse.json()
    assertDevtoolsViewV5(raw)
    const etag = upstreamResponse.headers.get('etag')
    if (!etag?.trim()) throw new Error('Runtime DevTools view is missing its ETag.')
    return { payload: raw, etag }
  } finally {
    clearTimeout(timeout)
  }
}

export async function handleStackemicRequest(
  req: IncomingMessage,
  res: ServerResponse,
  next: () => void,
  options: { allowedHosts?: readonly string[] } = {},
): Promise<void> {
  try {
    if (!isAllowedRequest(req.headers, options.allowedHosts)) {
      res.statusCode = 403
      res.setHeader('content-type', 'application/json')
      res.end(JSON.stringify({ error: 'request host or origin is not allowed' }))
      return
    }
    if (!req.url) return next()
    const url = new URL(req.url, 'http://devtools.local')

    if (url.pathname === '/stackemic/registrations/prune') {
      if (req.method !== 'POST') {
        res.statusCode = 405
        res.setHeader('allow', 'POST')
        res.end()
        return
      }
      const pruned = await pruneRuntimeRegistrations()
      res.statusCode = 200
      res.setHeader('content-type', 'application/json')
      res.end(JSON.stringify({ pruned }))
      return
    }

    if (url.pathname === '/stackemic/version') {
      res.statusCode = 200
      res.setHeader('content-type', 'application/json')
      res.end(
        JSON.stringify({
          name: '@lunisticai/stackemic-devtools',
          version: DEVTOOLS_VERSION,
          features: {
            source: 'project-catalog',
            projectSelector: true,
            cachedProjects: true,
          },
        }),
      )
      return
    }

    if (url.pathname === '/stackemic/projects') {
      const projects = (await discoverProjects()).map((project) => {
        if (project.source === 'cache') {
          const { view_path, ...publicProject } = project
          return publicProject
        }
        const { origin, ...publicProject } = project
        return publicProject
      })
      const payload = { projects }
      const etag = computeEtag(payload)
      const ifNoneMatch = req.headers['if-none-match']
      if (typeof ifNoneMatch === 'string' && ifNoneMatch === etag) {
        res.statusCode = 304
        res.setHeader('ETag', etag)
        res.setHeader('Cache-Control', 'no-store, max-age=0')
        res.end()
        return
      }
      res.statusCode = 200
      res.setHeader('content-type', 'application/json')
      res.setHeader('ETag', etag)
      res.setHeader('Cache-Control', 'no-store, max-age=0')
      res.end(JSON.stringify(payload))
      return
    }

    if (url.pathname === '/stackemic/view') {
      const instanceId = url.searchParams.get('instance_id')
      const projectKey = url.searchParams.get('project_key')
      if (!instanceId) {
        res.statusCode = 400
        res.setHeader('content-type', 'application/json')
        res.end(
          JSON.stringify({
            error: 'instance_id is required. Use /stackemic/projects to select a project.',
          }),
        )
        return
      }
      if (instanceId.startsWith(CACHED_INSTANCE_PREFIX)) {
        const cached = await resolveCachedProject(instanceId)
        if (!cached) {
          res.statusCode = 404
          res.setHeader('content-type', 'application/json')
          res.end(JSON.stringify({ error: `unknown instance_id: ${instanceId}` }))
          return
        }
        try {
          const { payload, etag } = await loadCachedView(cached.view_path)
          res.setHeader('ETag', etag)
          res.setHeader('Cache-Control', 'no-store, max-age=0')
          res.setHeader('X-Stackemic-Instance', cached.instance_id)
          res.setHeader('X-Stackemic-Source', 'cache')
          const ifNoneMatch = req.headers['if-none-match']
          if (typeof ifNoneMatch === 'string' && ifNoneMatch === etag) {
            res.statusCode = 304
            res.end()
            return
          }
          res.statusCode = 200
          res.setHeader('content-type', 'application/json')
          res.end(JSON.stringify(payload))
          return
        } catch (err: unknown) {
          res.statusCode = 503
          res.setHeader('content-type', 'application/json')
          res.end(JSON.stringify({ error: String((err as Error).message || err) }))
          return
        }
      }
      const selected = await resolveLiveProject(instanceId, { projectKey })
      if (!selected) {
        res.statusCode = 404
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify({ error: `unknown instance_id: ${instanceId}` }))
        return
      }
      try {
        const ifNoneMatch = req.headers['if-none-match']
        const { payload, etag } = await fetchDevtoolsView(selected.origin)
        if (typeof ifNoneMatch === 'string' && ifNoneMatch === etag) {
          res.statusCode = 304
          res.setHeader('ETag', etag)
          res.setHeader('Cache-Control', 'no-store, max-age=0')
          res.setHeader('X-Stackemic-Source', 'live')
          res.setHeader('X-Stackemic-Runtime-Origin', selected.origin)
          res.end()
          return
        }
        res.statusCode = 200
        res.setHeader('content-type', 'application/json')
        res.setHeader('ETag', etag)
        res.setHeader('Cache-Control', 'no-store, max-age=0')
        res.setHeader('X-Stackemic-Instance', selected.instance_id)
        res.setHeader('X-Stackemic-Source', 'live')
        res.setHeader('X-Stackemic-Runtime-Origin', selected.origin)
        res.end(JSON.stringify(payload))
        return
      } catch (err: unknown) {
        res.statusCode = 503
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify({ error: String((err as Error).message || err) }))
        return
      }
    }
    return next()
  } catch (err: unknown) {
    res.statusCode = 500
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ error: String((err as Error).message || err) }))
  }
}

export function artifactsMiddleware(): Plugin {
  return {
    name: 'stackemic-view-middleware',
    configureServer(server) {
      server.middlewares.use(handleStackemicRequest)
    },
  }
}
