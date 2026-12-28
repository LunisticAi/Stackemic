import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:net'
import path from 'node:path'

const packageRoot = process.cwd()
const workspaceRoot = path.resolve(packageRoot, '../../..')
const testDataRoot = path.join(workspaceRoot, '.test-data')

const availablePort = () => new Promise((resolve, reject) => {
  const server = createServer()
  server.once('error', reject)
  server.listen(0, '127.0.0.1', () => {
    const address = server.address()
    if (!address || typeof address === 'string') {
      server.close()
      reject(new Error('Could not allocate a Playwright web server port'))
      return
    }
    server.close((error) => error ? reject(error) : resolve(address.port))
  })
})

mkdirSync(testDataRoot, { recursive: true })
const cacheDir = mkdtempSync(path.join(testDataRoot, 'webmcp-e2e-'))
let succeeded = false

try {
  const backendPort = process.env.STACKEMIC_WEBMCP_BACKEND_PORT || String(await availablePort())
  let frontendPort = process.env.STACKEMIC_WEBMCP_FRONTEND_PORT || String(await availablePort())
  while (frontendPort === backendPort) frontendPort = String(await availablePort())

  const result = spawnSync(
    process.execPath,
    [
      path.join(packageRoot, 'node_modules/@playwright/test/cli.js'),
      'test',
      '--config=playwright.webmcp.config.ts',
      ...process.argv.slice(2),
    ],
    {
      cwd: packageRoot,
      env: {
        ...process.env,
        STACKEMIC_CACHE_DIR: cacheDir,
        STACKEMIC_WEBMCP_BACKEND_PORT: backendPort,
        STACKEMIC_WEBMCP_FRONTEND_PORT: frontendPort,
      },
      stdio: 'inherit',
    },
  )
  if (result.error) throw result.error
  succeeded = result.status === 0
  process.exitCode = result.status ?? 1
} finally {
  if (succeeded) rmSync(cacheDir, { recursive: true, force: true })
}
