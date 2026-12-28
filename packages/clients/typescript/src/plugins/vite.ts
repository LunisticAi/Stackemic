import { spawn, type ChildProcess } from 'node:child_process'
import fs from 'node:fs/promises'
import net, { type AddressInfo } from 'node:net'
import path from 'node:path'

import type { ConfigEnv, Plugin, ProxyOptions, UserConfig, ViteDevServer } from 'vite'

import { listProjects } from '../cache.js'
import { generateStackemicDeclarations } from '../declarations.js'
import { generateClientModule } from '../module.js'
import {
  loadStrictArtifactsForProjectKey,
  StackemicClientNotDefinedError,
  type LoadedProjectArtifacts,
} from '../project-cache.js'
import { resolveLiveRuntimeOrigin } from '../runtime-origin.js'
import type { StackemicClientArtifacts } from '../types.js'
import type { StackemicClientPlugin } from '../sdk/plugin.js'

export type StackemicViteOptions = {
  projectKey: string
  /** Name of a client that `clients.py` declares; the default client when omitted. */
  client?: string
  plugins?: readonly StackemicClientPlugin[]
  verbose?: boolean
  startupMaxWaitMs?: number
  retryDelayMs?: number
  /** Start the installed application runtime of `projectKey` with the dev server. */
  startRuntime?: boolean
}

const DEFAULT_STARTUP_MAX_WAIT_MS = 15000
const DEFAULT_RETRY_DELAY_MS = 250
const VIRTUAL_MODULE_ID = '/@id/virtual:stackemic'
// The backend writes several cache files per sync; one reload follows the burst.
const RELOAD_DEBOUNCE_MS = 100
const WATCHED_INDEX_FILES = new Set(['clients.json', 'meta.json'])

function resolveProjectIdentity(options: StackemicViteOptions): string {
  const projectKey = String(options.projectKey || '').trim()
  if (!projectKey) {
    throw new Error('Stackemic Vite plugin requires `projectKey`. Configure stackemic({ projectKey: "my-app" }).')
  }
  return projectKey
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function nonNegativeOrDefault(value: unknown, fallback: number): number {
  const n = Number(value)
  if (!Number.isFinite(n) || n < 0) return fallback
  return Math.floor(n)
}

function resolveStartupMaxWaitMs(
  configuredValue: unknown,
  command: ConfigEnv['command'] | null,
): number {
  if (configuredValue !== undefined && configuredValue !== null) {
    return nonNegativeOrDefault(configuredValue, DEFAULT_STARTUP_MAX_WAIT_MS)
  }
  if (command === 'serve') {
    return Number.POSITIVE_INFINITY
  }
  return DEFAULT_STARTUP_MAX_WAIT_MS
}

// Mirrors the browser runtime URL composition: a relative base URL prefixes
// endpoint paths that do not already start with it; an absolute or
// scheme-relative one leaves the dev server origin and needs no proxy.
function sameOriginRequestPath(baseUrl: string, endpointPath: string): string | null {
  if (/^[a-z][a-z0-9+.-]*:/i.test(baseUrl) || baseUrl.startsWith('//')) return null
  const basePath = baseUrl.replace(/\/+$/, '')
  let route = basePath && endpointPath.startsWith(basePath)
    ? endpointPath.slice(basePath.length) || '/'
    : endpointPath
  if (!route.startsWith('/')) route = `/${route}`
  return `${basePath}${route}`
}

function collectRoutePrefixes(artifacts: StackemicClientArtifacts, prefixes: Set<string>): void {
  for (const endpoint of Object.values(artifacts.endpoints)) {
    const requestPath = sameOriginRequestPath(artifacts.base_url, endpoint.path)
    const segment = requestPath?.split('/').find(Boolean)
    if (segment && !segment.includes('{')) prefixes.add(`/${segment}`)
  }
  for (const application of Object.values(artifacts.applications)) {
    if (application.artifacts) collectRoutePrefixes(application.artifacts, prefixes)
  }
}

function routePrefixes(artifacts: StackemicClientArtifacts): string[] {
  const prefixes = new Set<string>()
  collectRoutePrefixes(artifacts, prefixes)
  return [...prefixes].sort()
}

function proxyContext(prefix: string): string {
  return `^${prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?:/|\\?|$)`
}

// The Stackemic runtime startup contract (adapters answer it while the runtime
// starts): clients wait and send again only on this code.
const RUNTIME_NOT_READY_CODE = 'runtime_not_ready'
const CONNECTION_NOT_REACHED_CODES = new Set(['ECONNREFUSED', 'ECONNRESET'])

type ContractResponse = {
  statusCode: number
  headersSent?: boolean
  writableEnded?: boolean
  setHeader(name: string, value: string): unknown
  end(body?: string): unknown
}

function noLiveRuntimeMessage(projectKey: string): string {
  return `No live Stackemic runtime for projectKey "${projectKey}". Start the backend in dev mode with the same projectKey, and ensure frontend and backend share one STACKEMIC_CACHE_DIR root.`
}

function answerRuntimeNotReady(res: ContractResponse, message: string): void {
  res.statusCode = 503
  res.setHeader('content-type', 'application/json; charset=utf-8')
  res.setHeader('cache-control', 'no-store, max-age=0')
  res.setHeader('retry-after', '1')
  res.end(JSON.stringify({ detail: { code: RUNTIME_NOT_READY_CODE, message } }))
}

type RuntimeOrigin = () => Promise<string | null>

function runtimeProxy(
  projectKey: string,
  resolveOrigin: RuntimeOrigin,
  unavailableMessage: () => string,
): ProxyOptions {
  let proxyOptions: ProxyOptions | undefined
  return {
    changeOrigin: true,
    ws: true,
    configure(proxy, options) {
      proxyOptions = options
      // Vite adds its own error handler after this one and skips a sent response.
      // A refused or reset connection never reached the runtime, so it is the
      // startup contract and not a gateway failure.
      proxy.on('error', (error: NodeJS.ErrnoException, _req: unknown, res: unknown) => {
        const response = res as Partial<ContractResponse> | undefined
        if (!response || typeof response.setHeader !== 'function') return
        if (response.headersSent || response.writableEnded) return
        if (!CONNECTION_NOT_REACHED_CODES.has(String(error?.code ?? ''))) return
        answerRuntimeNotReady(
          response as ContractResponse,
          `The Stackemic runtime for projectKey "${projectKey}" is not accepting connections yet.`,
        )
      })
    },
    // Vite reads the proxy target when it forwards each request, so the dev
    // server follows backend restarts on another port without a restart.
    async bypass(req, res) {
      const origin = await resolveOrigin()
      if (origin && proxyOptions) {
        proxyOptions.target = origin
        return undefined
      }
      if (!res) return false
      answerRuntimeNotReady(res, unavailableMessage())
      return req.url ?? '/'
    },
  }
}

const LAUNCH_HOST = '127.0.0.1'
// The launcher releases its listener lease on SIGINT; a launcher that does not
// exit within this grace period is killed.
const LAUNCH_STOP_GRACE_MS = 5000
const STACKEMIC_CLI = 'stackemic'
// The exit report keeps at most this many characters of the launcher's last stderr line.
const LAUNCH_ERROR_LINE_LIMIT = 2000

function freeLoopbackPort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const probe = net.createServer()
    probe.once('error', reject)
    probe.listen(0, LAUNCH_HOST, () => {
      const { port } = probe.address() as AddressInfo
      probe.close(() => resolve(port))
    })
  })
}

function virtualEnvironmentCli(root: string): string {
  return process.platform === 'win32'
    ? path.join(root, '.venv', 'Scripts', `${STACKEMIC_CLI}.exe`)
    : path.join(root, '.venv', 'bin', STACKEMIC_CLI)
}

async function isFile(candidate: string): Promise<boolean> {
  try {
    return (await fs.stat(candidate)).isFile()
  } catch {
    return false
  }
}

// The backend project records its root in the shared cache. Before its first
// start there is no record, so the Vite root and its parents are searched too.
// Without a project virtual environment, `stackemic` comes from PATH.
async function resolveStackemicCli(projectKey: string, viteRoot: string): Promise<string> {
  const roots: string[] = []
  for (const project of await listProjects()) {
    const projectRoot = project.meta.project_root
    if (String(project.meta.project_key ?? '').trim() === projectKey && typeof projectRoot === 'string' && projectRoot) {
      roots.push(path.resolve(projectRoot))
    }
  }
  for (let directory = path.resolve(viteRoot); ; directory = path.dirname(directory)) {
    roots.push(directory)
    if (path.dirname(directory) === directory) break
  }
  for (const root of roots) {
    const candidate = virtualEnvironmentCli(root)
    if (await isFile(candidate)) return candidate
  }
  return STACKEMIC_CLI
}

type RuntimeLauncher = {
  origin(): string | null
  /** Why the launcher no longer serves, or null while it serves or starts. */
  failure(): string | null
  start(viteRoot: string): Promise<void>
  retain(server: ViteDevServer): void
}

// Runs `stackemic launch <projectKey> asgi`, the HTTP sibling of `stackemic launch
// <app> mcp`: it starts or reuses the supervised application runtime and holds a
// loopback listener lease while it runs. A plugin instance keeps one launcher
// across dev server restarts.
function createRuntimeLauncher(projectKey: string): RuntimeLauncher {
  let child: ChildProcess | null = null
  let origin: string | null = null
  let failure: string | null = null
  const servers = new Set<object>()

  function release(): void {
    child = null
    origin = null
    process.off('exit', stop)
  }

  function fail(message: string): void {
    failure = message
    console.error(`[stackemic] ${message}`)
  }

  function stop(): void {
    const running = child
    release()
    if (!running || running.exitCode !== null || running.signalCode !== null) return
    running.kill(process.platform === 'win32' ? undefined : 'SIGINT')
    const timer = setTimeout(() => {
      if (running.exitCode === null && running.signalCode === null) running.kill('SIGKILL')
    }, LAUNCH_STOP_GRACE_MS)
    timer.unref()
  }

  return {
    origin: () => origin,
    failure: () => failure,
    async start(viteRoot: string) {
      if (child) return
      const [program, port] = await Promise.all([resolveStackemicCli(projectKey, viteRoot), freeLoopbackPort()])
      if (child) return
      const argv = ['launch', projectKey, 'asgi', '--host', LAUNCH_HOST, '--port', String(port)]
      // The launcher's stderr stays visible; its last line names why it exited.
      const started = spawn(program, argv, { stdio: ['ignore', 'inherit', 'pipe'] })
      child = started
      failure = null
      process.on('exit', stop)
      origin = `http://${LAUNCH_HOST}:${port}`
      let lastErrorLine = ''
      let pendingError = ''
      started.stderr?.on('data', (chunk: Buffer) => {
        process.stderr.write(chunk)
        const lines = (pendingError + chunk.toString('utf8')).split(/\r?\n/)
        pendingError = (lines.pop() ?? '').slice(-LAUNCH_ERROR_LINE_LIMIT)
        const last = lines.map((line) => line.trim()).filter(Boolean).pop()
        if (last) lastErrorLine = last.slice(-LAUNCH_ERROR_LINE_LIMIT)
      })
      started.on('error', (error: Error) => {
        if (child !== started) return
        release()
        fail(
          `The Stackemic runtime for projectKey "${projectKey}" did not start: ${error.message}. Install stackemic in the backend virtual environment (.venv) or on PATH.`,
        )
      })
      // 'close' follows the end of stderr, so the last line is complete.
      started.on('close', (code: number | null, signal: NodeJS.Signals | null) => {
        // A launcher stopped by the plugin is no longer the current child.
        if (child !== started) return
        release()
        const reason = signal ? `signal ${signal}` : `code ${code}`
        const lastLine = pendingError.trim() || lastErrorLine
        const cause = lastLine ? `: ${lastLine}` : ''
        fail(
          `The Stackemic runtime launcher for projectKey "${projectKey}" exited with ${reason}${cause}. Restart the dev server to start it again.`,
        )
      })
    },
    retain(server: ViteDevServer) {
      // A restart creates the next dev server before it closes the current one,
      // so the launcher stops only when the last retained server closes. In
      // middleware mode there is no HTTP server: the launcher stops with the process.
      const httpServer = server.httpServer
      if (!httpServer) return
      servers.add(httpServer)
      httpServer.once('close', () => {
        servers.delete(httpServer)
        if (servers.size === 0) stop()
      })
    },
  }
}

export function generateDeclarationsFromArtifacts(
  raw: unknown,
  plugins?: readonly StackemicClientPlugin[]
): string {
  return generateStackemicDeclarations(raw, plugins)
}

export function stackemic(options: StackemicViteOptions): Plugin {
  const projectKey = resolveProjectIdentity(options)
  if (options.startRuntime !== undefined && typeof options.startRuntime !== 'boolean') {
    throw new Error('Stackemic Vite plugin `startRuntime` must be true or false.')
  }
  const launcher = options.startRuntime ? createRuntimeLauncher(projectKey) : null
  const resolveOrigin: RuntimeOrigin = launcher
    ? async () => launcher.origin()
    : () => resolveLiveRuntimeOrigin(projectKey)
  const unavailableMessage = (): string =>
    launcher?.failure() ??
    (launcher
      ? `The Stackemic runtime for projectKey "${projectKey}" is starting.`
      : noLiveRuntimeMessage(projectKey))
  const client = String(options.client ?? '').trim() || undefined
  const label = client ? `${projectKey}, client ${client}` : projectKey
  const verbose = options.verbose ?? process.env.NODE_ENV !== 'production'
  const retryDelayMs = nonNegativeOrDefault(options.retryDelayMs, DEFAULT_RETRY_DELAY_MS)

  let code: string | null = null
  let contractSha256: string | null = null
  let contractPrefixes: string[] = []
  let contractEndpointIds = new Set<string>()
  let selectedArtifactPath: string | null = null
  let projectDirectory: string | null = null
  let stopWatching: (() => void) | null = null
  let startupMaxWaitMs = resolveStartupMaxWaitMs(options.startupMaxWaitMs, null)

  function adoptContract(loaded: LoadedProjectArtifacts<StackemicClientArtifacts>, nextCode: string): void {
    code = nextCode
    contractSha256 = loaded.source.sha256
    contractPrefixes = routePrefixes(loaded.payload)
    contractEndpointIds = new Set(Object.keys(loaded.payload.endpoints))
    selectedArtifactPath = path.resolve(loaded.source.artifactPath)
    projectDirectory = loaded.source.projectDirectory
  }

  async function loadArtifacts(): Promise<StackemicClientArtifacts> {
    const startMs = Date.now()
    let attempt = 0

    if (verbose) {
      console.log(`[stackemic] Resolving cached artifacts for projectKey ${label}`)
    }

    while (true) {
      attempt += 1
      const elapsedMs = Date.now() - startMs
      let loaded: LoadedProjectArtifacts<StackemicClientArtifacts> | null
      try {
        loaded = await loadStrictArtifactsForProjectKey(projectKey, client)
      } catch (error: unknown) {
        // A starting backend rewrites the clients index after it loads clients.py,
        // so an index from an earlier run can lack the client until then.
        if (!(error instanceof StackemicClientNotDefinedError) || elapsedMs >= startupMaxWaitMs) throw error
        loaded = null
      }
      if (loaded) {
        adoptContract(loaded, generateClientModule(loaded.payload, options.plugins, 'esm'))
        return loaded.payload
      }

      if (elapsedMs >= startupMaxWaitMs) {
        throw new Error(
          `Stackemic artifacts for projectKey "${projectKey}" were not found in the local cache. Start the backend with the same projectKey, and ensure frontend and backend share one STACKEMIC_CACHE_DIR root.`
        )
      }

      if (verbose) {
        console.log(
          `[stackemic] No cached artifacts for projectKey ${projectKey} yet (attempt ${attempt}, ${elapsedMs}ms). Retrying...`
        )
      }
      if (retryDelayMs > 0) await sleep(retryDelayMs)
    }
  }

  return {
    name: 'stackemic:virtual',
    enforce: 'pre',
    async config(config: UserConfig, env: ConfigEnv): Promise<UserConfig | undefined> {
      startupMaxWaitMs = resolveStartupMaxWaitMs(options.startupMaxWaitMs, env.command)
      if (verbose && !Number.isFinite(startupMaxWaitMs)) {
        console.log('[stackemic] Dev server mode: waiting for cached runtime artifacts until the backend is ready.')
      }
      // The launched runtime publishes the artifacts that the next step waits for.
      if (launcher && env.command === 'serve') await launcher.start(config.root ?? process.cwd())
      const artifacts = await loadArtifacts()
      if (env.command !== 'serve') return undefined
      const prefixes = routePrefixes(artifacts)
      if (!prefixes.length) return undefined
      if (verbose) {
        const target = launcher ? `the started runtime at ${launcher.origin()}` : 'the live runtime'
        console.log(`[stackemic] Proxying ${prefixes.join(', ')} to ${target} for projectKey ${projectKey}`)
      }
      return {
        server: {
          proxy: Object.fromEntries(
            prefixes.map((prefix) => [
              proxyContext(prefix),
              runtimeProxy(projectKey, resolveOrigin, unavailableMessage),
            ]),
          ),
        },
      }
    },
    configureServer(server: ViteDevServer) {
      launcher?.retain(server)
      if (!selectedArtifactPath || !projectDirectory) return
      const watchedDirectories = new Set([path.dirname(selectedArtifactPath), projectDirectory])
      const logger = server.config.logger
      let timer: NodeJS.Timeout | null = null
      let queue: Promise<void> = Promise.resolve()
      let closed = false

      // A failed or partial read keeps the last valid module in service.
      async function refreshContract(): Promise<void> {
        let loaded: LoadedProjectArtifacts<StackemicClientArtifacts> | null
        let nextCode: string
        try {
          loaded = await loadStrictArtifactsForProjectKey(projectKey, client)
          if (!loaded || loaded.source.sha256 === contractSha256) return
          nextCode = generateClientModule(loaded.payload, options.plugins, 'esm')
        } catch (error: unknown) {
          const detail = error instanceof Error ? error.message : String(error)
          logger.error(`[stackemic] Keeping the previous contract for ${label}: ${detail}`)
          return
        }
        if (closed) return

        const previousEndpointIds = contractEndpointIds
        const previousPrefixes = contractPrefixes.join(',')
        adoptContract(loaded, nextCode)
        const added = [...contractEndpointIds].filter((id) => !previousEndpointIds.has(id)).length
        const removed = [...previousEndpointIds].filter((id) => !contractEndpointIds.has(id)).length
        if (verbose) {
          logger.info(
            `[stackemic] Contract reloaded for ${label} (sha256 ${loaded.source.sha256.slice(0, 8)}, ${contractEndpointIds.size} endpoints, +${added}/-${removed})`,
          )
        }
        for (const directory of [path.dirname(selectedArtifactPath!), projectDirectory!]) {
          if (!watchedDirectories.has(directory)) {
            watchedDirectories.add(directory)
            server.watcher.add(directory)
          }
        }

        // The dev proxy is built from the route prefixes when the server starts.
        if (contractPrefixes.join(',') !== previousPrefixes) {
          await server.restart()
          return
        }
        for (const environment of Object.values(server.environments)) {
          const virtualModule = environment.moduleGraph.getModuleById(VIRTUAL_MODULE_ID)
          if (virtualModule) environment.moduleGraph.invalidateModule(virtualModule)
        }
        server.ws.send({ type: 'full-reload', path: '*' })
      }

      function onCacheEvent(file: string): void {
        const resolved = path.resolve(file)
        const isSelectedArtifact = resolved === selectedArtifactPath
        const isIndexFile =
          WATCHED_INDEX_FILES.has(path.basename(resolved)) && path.dirname(resolved) === projectDirectory
        if (!isSelectedArtifact && !isIndexFile) return
        if (timer) clearTimeout(timer)
        timer = setTimeout(() => {
          queue = queue.then(refreshContract).catch((error: unknown) => {
            const detail = error instanceof Error ? error.message : String(error)
            logger.error(`[stackemic] Contract reload failed for ${label}: ${detail}`)
          })
        }, RELOAD_DEBOUNCE_MS)
      }

      // The backend publishes by atomic rename, so watch the directory, not the files.
      for (const directory of watchedDirectories) server.watcher.add(directory)
      server.watcher.on('add', onCacheEvent)
      server.watcher.on('change', onCacheEvent)
      server.watcher.on('unlink', onCacheEvent)
      stopWatching = () => {
        closed = true
        if (timer) clearTimeout(timer)
      }
    },
    closeBundle() {
      stopWatching?.()
      stopWatching = null
    },
    async buildStart() {
      if (!code) await loadArtifacts()
    },
    resolveId(id: string) {
      if (id === 'virtual:stackemic' || id === 'stackemic') return '/@id/virtual:stackemic'
      return null
    },
    async load(id: string) {
      if (id !== '/@id/virtual:stackemic') return null
      if (!code) await loadArtifacts()
      return code
    },
  }
}
