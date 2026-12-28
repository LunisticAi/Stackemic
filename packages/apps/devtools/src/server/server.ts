import fs from 'node:fs'
import fsPromises from 'node:fs/promises'
import http, { type IncomingMessage, type ServerResponse } from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { isAllowedRequest } from '../../requestGuard.js'
import { stackemicApiHandler } from './stackemicApi.js'

const contentTypes: Record<string, string> = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
}

export function createDevtoolsServer(
  options: { staticRoot?: string; allowedHosts?: readonly string[] } = {},
): http.Server {
  const staticRoot = options.staticRoot || path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
  const allowedHosts = options.allowedHosts ?? []
  return http.createServer((req, res) => {
    void (async () => {
      if (!isAllowedRequest(req.headers, allowedHosts)) {
        res.statusCode = 403
        res.setHeader('content-type', 'text/plain; charset=utf-8')
        res.end('request host or origin is not allowed\n')
        return
      }
      if (req.url?.startsWith('/stackemic/')) {
        await stackemicApiHandler(req, res, () => void serveSpa(req, res, staticRoot), { allowedHosts })
        return
      }
      await serveSpa(req, res, staticRoot)
    })().catch((error: unknown) => {
      if (res.headersSent) {
        res.destroy(error instanceof Error ? error : new Error(String(error)))
        return
      }
      res.statusCode = 500
      res.setHeader('content-type', 'application/json')
      res.end(JSON.stringify({ error: String(error instanceof Error ? error.message : error) }))
    })
  })
}

async function resolveStaticFile(staticRoot: string, candidate: string): Promise<string | null> {
  try {
    const [realRoot, realCandidate] = await Promise.all([
      fsPromises.realpath(staticRoot),
      fsPromises.realpath(candidate),
    ])
    const rootPrefix = realRoot + path.sep
    if (realCandidate !== realRoot && !realCandidate.startsWith(rootPrefix)) return null
    return (await fsPromises.stat(realCandidate)).isFile() ? realCandidate : null
  } catch {
    return null
  }
}

async function serveSpa(req: IncomingMessage, res: ServerResponse, staticRoot: string): Promise<void> {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.statusCode = 405
    res.setHeader('allow', 'GET, HEAD')
    res.end()
    return
  }
  const requestPath = new URL(req.url || '/', 'http://devtools.local').pathname
  const relativePath = requestPath === '/' ? 'index.html' : requestPath.slice(1)
  const candidate = path.resolve(staticRoot, relativePath)
  const safeRoot = path.resolve(staticRoot) + path.sep
  const filePath = candidate.startsWith(safeRoot) ? candidate : ''
  const resolved =
    (filePath ? await resolveStaticFile(staticRoot, filePath) : null) ||
    (await resolveStaticFile(staticRoot, path.join(staticRoot, 'index.html')))
  if (!resolved) {
    res.statusCode = 404
    res.setHeader('content-type', 'text/plain; charset=utf-8')
    res.end('DevTools UI is not built. Run npm run build.\n')
    return
  }
  try {
    const stat = await fsPromises.stat(resolved)
    res.statusCode = 200
    res.setHeader('content-type', contentTypes[path.extname(resolved)] || 'application/octet-stream')
    res.setHeader('content-length', stat.size)
    if (req.method === 'HEAD') {
      res.end()
      return
    }
    fs.createReadStream(resolved).pipe(res)
  } catch {
    res.statusCode = 404
    res.setHeader('content-type', 'text/plain; charset=utf-8')
    res.end('DevTools UI is not built. Run npm run build.\n')
  }
}
