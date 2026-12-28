import path from 'node:path'

import { defineConfig } from '@playwright/test'

const host = '127.0.0.1'
const requiredEnvironment = (name: string) => {
  const value = process.env[name]
  if (!value) throw new Error(`${name} is required; run npm run test:e2e:webmcp`)
  return value
}
const requiredPort = (name: string) => {
  const port = Number(requiredEnvironment(name))
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error(`${name} must be a valid TCP port`)
  return port
}
const backendPort = requiredPort('STACKEMIC_WEBMCP_BACKEND_PORT')
const frontendPort = requiredPort('STACKEMIC_WEBMCP_FRONTEND_PORT')
const projectKey = process.env.STACKEMIC_WEBMCP_PROJECT_KEY || 'typescript-webmcp-e2e'
const cacheDir = requiredEnvironment('STACKEMIC_CACHE_DIR')
const baseURL = `http://${host}:${frontendPort}`
const stackemicSource = path.resolve(process.cwd(), '../../stackemic/src')
const reuseExistingServer = !process.env.CI && process.env.STACKEMIC_WEBMCP_REUSE_SERVER === '1'
const native = process.env.STACKEMIC_WEBMCP_NATIVE === '1'
const chromePath = process.env.STACKEMIC_WEBMCP_CHROME_PATH
const launchOptions = {
  args: ['--enable-experimental-web-platform-features'],
  headless: process.env.STACKEMIC_WEBMCP_HEADED !== '1',
  ...(chromePath ? { executablePath: chromePath } : {}),
}
const serviceEnv = {
  ...process.env,
  PYTHONPATH: [stackemicSource, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter),
  STACKEMIC_CACHE_DIR: cacheDir,
  STACKEMIC_WEBMCP_PROJECT_KEY: projectKey,
  STACKEMIC_WEBMCP_BACKEND_PORT: String(backendPort),
  STACKEMIC_WEBMCP_DATABASE: path.join(cacheDir, 'fixture.sqlite3'),
}

export default defineConfig({
  testDir: './tests',
  testMatch: ['webmcp.e2e.ts'],
  outputDir: path.join(cacheDir, 'test-results'),
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? 'line' : 'list',
  use: {
    baseURL,
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
  },
  projects: [{
    name: native ? 'native-chrome' : 'chromium',
    use: {
      browserName: 'chromium',
      ...(native && !chromePath ? { channel: 'chrome' } : {}),
      ...(native ? { launchOptions } : {}),
    },
  }],
  webServer: [
    {
      command: `uv run python -m uvicorn tests.e2e.webmcp.backend:app --host ${host} --port ${backendPort}`,
      port: backendPort,
      reuseExistingServer,
      env: serviceEnv,
      timeout: 120000,
    },
    {
      command: `node node_modules/vite/bin/vite.js --config tests/e2e/webmcp/vite.config.ts --host ${host} --port ${frontendPort}`,
      port: frontendPort,
      reuseExistingServer,
      env: serviceEnv,
      timeout: 120000,
    },
  ],
})
