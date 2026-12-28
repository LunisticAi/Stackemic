import { spawn, type ChildProcess } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test } from '@playwright/test'
import { assertDevtoolsViewV5 } from '../src/devtoolsView'

const appRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repositoryRoot = path.resolve(appRoot, '../../..')
const cacheRoot = process.env.STACKEMIC_CACHE_DIR
  ? path.resolve(process.env.STACKEMIC_CACHE_DIR)
  : null
const python = process.env.STACKEMIC_TEST_PYTHON || path.join(
  repositoryRoot,
  process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python',
)
const fixture = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures/devtools_runtime.py')

function waitForExit(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve()
  return new Promise((resolve) => child.once('exit', () => resolve()))
}

async function stopRuntime(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return
  const exited = waitForExit(child)
  child.kill('SIGTERM')
  let timer: NodeJS.Timeout | undefined
  await Promise.race([
    exited,
    new Promise<void>((resolve) => { timer = setTimeout(resolve, 5000) }),
  ])
  if (timer) clearTimeout(timer)
  if (child.exitCode === null && child.signalCode === null) {
    const forceExit = waitForExit(child)
    child.kill('SIGKILL')
    await forceExit
  }
}

test('adapter documentation matches runtime and middleware, and follows source changes', async ({ page }, testInfo) => {
  test.setTimeout(60_000)
  if (!cacheRoot) throw new Error('STACKEMIC_CACHE_DIR must be set by the Playwright configuration')

  const projectRoot = await mkdtemp(path.join(repositoryRoot, '.test-data/devtools-live-runtime-'))
  const child = spawn(python, [fixture, projectRoot], {
    cwd: repositoryRoot,
    env: {
      ...process.env,
      STACKEMIC_CACHE_DIR: cacheRoot,
      STACKEMIC_MODE: 'dev',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  })

  let output = ''
  let errorOutput = ''
  let startupLine = ''
  const spawnState: { error: Error | null } = { error: null }
  child.on('error', (error) => { spawnState.error = error })
  child.stdout?.on('data', (chunk: Buffer) => {
    output += chunk.toString()
    startupLine ||= output.split(/\r?\n/).find((line) => line.startsWith('{')) || ''
  })
  child.stderr?.on('data', (chunk: Buffer) => { errorOutput += chunk.toString() })

  try {
    await expect.poll(() => {
      if (spawnState.error) throw new Error(`Could not start Python fixture: ${spawnState.error.message}`)
      if (child.exitCode !== null) throw new Error(`Python fixture exited ${child.exitCode}: ${errorOutput}`)
      return startupLine
    }, { timeout: 20_000 }).not.toBe('')

    const startup = JSON.parse(startupLine) as { port: number; project_key: string }
    const runtimeOrigin = `http://127.0.0.1:${startup.port}`
    const expectedGraph: unknown = JSON.parse(await readFile(path.join(projectRoot, 'api-config.json'), 'utf8'))

    await expect.poll(async () => {
      try {
        const response = await page.request.get(`${runtimeOrigin}/_stackemic/devtools/view`)
        return response.status()
      } catch {
        return 0
      }
    }, { timeout: 20_000 }).toBe(200)

    const runtimeResponse = await page.request.get(`${runtimeOrigin}/_stackemic/devtools/view`)
    expect(runtimeResponse.ok()).toBeTruthy()
    const runtimeView: unknown = await runtimeResponse.json()
    assertDevtoolsViewV5(runtimeView)
    expect(runtimeView.app_graph).toEqual(expectedGraph)
    expect(runtimeView.version).toBe(5)
    expect(Object.keys(runtimeView.adapter_documents).sort()).toEqual([
      'cli', 'clients', 'fastmcp', 'starlette', 'swagger', 'webmcp',
    ])

    const mcpDocument = runtimeView.adapter_documents.fastmcp
    expect(mcpDocument.surfaces.map((surface) => surface.name).sort()).toEqual([
      'auditor', 'operator',
    ])
    const liveCheckRoute = Object.values(runtimeView.endpoints).find((value) =>
      value.method === 'GET' && value.path.includes('live-check'),
    )
    expect(liveCheckRoute).toBeTruthy()
    const liveCheckMcpEntities = mcpDocument.entities.filter((entity) =>
      entity.route_id !== null && runtimeView.route_endpoint_ids[entity.route_id] === liveCheckRoute!.id,
    )
    expect(liveCheckMcpEntities.map((entity) => entity.kind).sort()).toEqual([
      'mcp.prompt', 'mcp.tool',
    ])
    expect(mcpDocument.surfaces.flatMap((surface) => surface.requirements).some((requirement) =>
      requirement.title === 'Caller identity and access' && requirement.status === 'unknown',
    )).toBeTruthy()
    const auditorTool = mcpDocument.entities.find((entity) => entity.name === 'live_detail')
    expect(auditorTool?.native_contract.inputSchema).toMatchObject({
      type: 'object',
      properties: { verbose: { type: 'boolean' } },
    })
    expect(runtimeView.adapter_documents.swagger.entities[0]?.native_contract).toHaveProperty('document_path')
    expect(runtimeView.adapter_documents.webmcp.entities[0]?.native_contract).toHaveProperty('endpoint_id')
    expect(runtimeView.adapter_documents.cli.entities.length).toBeGreaterThan(0)

    const catalog: { runtime?: { project_key: string; instance_id: string } } = {}
    await expect.poll(async () => {
      const projectsResponse = await page.request.get('/stackemic/projects')
      expect(projectsResponse.ok()).toBeTruthy()
      const projectsPayload = await projectsResponse.json() as {
        projects: Array<{ project_key: string; instance_id: string }>
      }
      catalog.runtime = projectsPayload.projects
        .find((project) => project.project_key === startup.project_key)
      return catalog.runtime?.project_key
    }, { timeout: 20_000 }).toBe(startup.project_key)
    const runtime = catalog.runtime
    if (!runtime) throw new Error(`Runtime not found in DevTools catalog: ${startup.project_key}`)

    const middlewareResponse = await page.request.get(
      `/stackemic/view?instance_id=${encodeURIComponent(runtime.instance_id)}&project_key=${encodeURIComponent(startup.project_key)}`,
    )
    expect(middlewareResponse.ok()).toBeTruthy()
    const middlewareView: unknown = await middlewareResponse.json()
    assertDevtoolsViewV5(middlewareView)
    expect(middlewareView.app_graph).toEqual(runtimeView.app_graph)
    expect(middlewareView.adapter_documents).toEqual(runtimeView.adapter_documents)
    expect(runtimeResponse.headers()['etag']).toBeTruthy()
    expect(middlewareResponse.headers()['etag']).toBe(runtimeResponse.headers()['etag'])

    await page.goto('/')
    const sourcePicker = page.getByTestId('source-picker-button')
    await expect(sourcePicker).toBeVisible()
    await sourcePicker.click()
    await page.getByRole('menuitem', { name: path.basename(projectRoot), exact: true }).click()

    const graphTab = page.getByRole('tab', { name: 'Graph', exact: true })
    await graphTab.click()
    const graphJson = page.getByLabel('Full app graph JSON')
    await expect(graphJson).toBeVisible()
    expect(JSON.parse((await graphJson.textContent()) || 'null')).toEqual(expectedGraph)
    await page.screenshot({ path: testInfo.outputPath('devtools-live-app-graph.png'), fullPage: true })

    await page.getByRole('tab', { name: 'Adapters', exact: true }).click()
    for (const output of ['starlette', 'fastmcp', 'cli', 'swagger', 'webmcp']) {
      await expect(page.getByRole('button', { name: new RegExp(`${output} ·`) })).toBeVisible()
    }
    await page.getByRole('button', { name: /fastmcp · \d+ entities/ }).click()
    const fastMcpViews = page.getByRole('tablist', { name: 'FastMCP views' })
    await expect(page.getByText('Caller identity and access', { exact: true }).first()).toBeVisible()
    await expect(page.getByText('No surfaces configured.', { exact: true })).toHaveCount(0)
    await fastMcpViews.getByRole('tab', { name: 'json', exact: true }).click()
    await expect(page.getByText(/operator/).first()).toBeVisible()
    await fastMcpViews.getByRole('tab', { name: 'overview', exact: true }).click()
    await page.getByRole('button', { name: /Live Detail/ }).first().click()
    const liveDetailTabs = page.getByRole('tablist', { name: 'live_detail details' })
    const adapterPanel = page.getByRole('tabpanel').filter({ has: liveDetailTabs })
    await expect(adapterPanel.getByText('Surface', { exact: true }).locator('xpath=following-sibling::dd')).toHaveText('auditor')
    for (const tab of ['overview', 'inputs', 'outputs', 'examples', 'json']) {
      await expect(liveDetailTabs.getByRole('tab', { name: tab, exact: true })).toBeVisible()
    }
    await liveDetailTabs.getByRole('tab', { name: 'inputs', exact: true }).click()
    await expect(page.getByText(/verbose/).first()).toBeVisible()
    await liveDetailTabs.getByRole('tab', { name: 'json', exact: true }).click()
    await expect(page.getByText(/inputSchema/)).toBeVisible()

    await page.getByRole('tab', { name: 'Explorer', exact: true }).click()
    await expect(page.getByLabel('Stack-first navigation')).toBeVisible()
    const endpoint = liveCheckRoute
    const treeSearch = page.getByRole('searchbox', { name: 'Search navigation tree' })
    await treeSearch.fill('live-check')
    await page.getByRole('row', { name: new RegExp(`GET ${endpoint!.path}`) }).click()
    await expect(page.getByRole('tab', { name: 'Overview', exact: true })).toBeVisible()
    await page.getByRole('tablist', { name: `GET ${endpoint!.path} views` }).getByRole('tab', { name: 'FastMCP', exact: true }).click()
    await expect(page.getByRole('button', { name: /mcp\.tool/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /mcp\.prompt/ })).toBeVisible()

    await page.getByTestId('source-picker-button').click()
    await page.getByRole('menuitem', { name: 'Exhaustive Scenarios' }).click()
    await expect(page.getByRole('tab', { name: 'Explorer', exact: true })).toHaveAttribute('aria-selected', 'true')
    await page.getByTestId('source-picker-button').click()
    await page.getByRole('menuitem', { name: path.basename(projectRoot), exact: true }).click()
    await page.getByRole('tab', { name: 'Adapters', exact: true }).click()
    await expect(page.getByRole('navigation', { name: 'Adapter outputs' }).getByRole('button', { name: /cli · \d+ entities/ })).toHaveAttribute('aria-current', 'true')

    const readResult = await page.request.get(`${runtimeOrigin}${endpoint!.path}`)
    expect(readResult.ok()).toBeTruthy()
    expect(await readResult.json()).toEqual({ status: 'live', source: 'python-stackemic-runtime' })
  } catch (error) {
    await page.screenshot({ path: testInfo.outputPath('devtools-live-failure.png'), fullPage: true }).catch(() => undefined)
    await testInfo.attach('python-runtime-log', {
      body: `Python stdout:\n${output}\nPython stderr:\n${errorOutput}`,
      contentType: 'text/plain',
    })
    throw error
  } finally {
    await stopRuntime(child)
    await page.request.get('/stackemic/projects').catch(() => undefined)
    await rm(projectRoot, { recursive: true, force: true })
  }
})
