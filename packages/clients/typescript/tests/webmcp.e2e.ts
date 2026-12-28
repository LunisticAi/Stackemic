import { test, expect, type Page } from '@playwright/test'

type WebMCPTool = {
  name: string
  title?: string | null
  description: string
  inputSchema?: string | Record<string, unknown>
}

const native = process.env.STACKEMIC_WEBMCP_NATIVE === '1'

const installDraftModelContext = async (page: Page) => {
  await page.addInitScript(() => {
    const tools = new Map<string, WebMCPTool & { inputSchema?: Record<string, unknown>, execute: Function }>()
    const modelContext = {
      async registerTool(tool: WebMCPTool & { inputSchema?: Record<string, unknown>, execute: Function }, options: { signal?: AbortSignal } = {}) {
        if (!tool || typeof tool.name !== 'string' || typeof tool.execute !== 'function') {
          throw new TypeError('Invalid WebMCP tool')
        }
        if (!/^[A-Za-z0-9_.-]{1,128}$/.test(tool.name) || !tool.description) {
          throw new DOMException('Invalid WebMCP tool metadata', 'InvalidStateError')
        }
        if (tools.has(tool.name)) throw new DOMException('Tool already registered', 'InvalidStateError')
        if (options.signal?.aborted) throw options.signal.reason
        if (tool.inputSchema !== undefined) JSON.stringify(tool.inputSchema)
        tools.set(tool.name, tool)
        options.signal?.addEventListener('abort', () => tools.delete(tool.name), { once: true })
      },
      async getTools() {
        return [...tools.values()].map(({ execute, inputSchema, ...tool }) => ({
          ...tool,
          inputSchema: inputSchema === undefined ? '' : JSON.stringify(inputSchema),
        }))
      },
      async executeTool(registeredTool: WebMCPTool, input: unknown = {}, options: { signal?: AbortSignal } = {}) {
        const tool = tools.get(registeredTool.name)
        if (!tool) throw new DOMException(`Unknown WebMCP tool: ${registeredTool.name}`, 'NotFoundError')
        if (!input || typeof input !== 'object' || Array.isArray(input)) throw new TypeError('Tool input must be a JSON object')
        if (options.signal?.aborted) throw options.signal.reason
        const execution = new AbortController()
        options.signal?.addEventListener('abort', () => execution.abort(options.signal?.reason), { once: true })
        const result = await tool.execute(JSON.parse(JSON.stringify(input)), { signal: execution.signal })
        return JSON.stringify(result)
      },
    }
    Object.defineProperty(document, 'modelContext', { configurable: true, value: modelContext })
  })
}

test.describe('WebMCP browser adapter integration', () => {
  const browserErrors: string[] = []

  test.beforeEach(async ({ page }) => {
    browserErrors.length = 0
    if (!native) await installDraftModelContext(page)
    page.on('console', (message) => {
      if (message.type() === 'error') browserErrors.push(`console: ${message.text()}`)
    })
    page.on('pageerror', (error) => browserErrors.push(`page: ${error.message}`))
  })

  test('exposes only selected tools and executes against the live backend', async ({ page }) => {
    test.skip(native, 'Portable WebMCP assertions do not apply to native WebMCP')
    await page.goto('/')

    expect(await page.evaluate(() => window.isSecureContext)).toBe(true)
    await expect.poll(() => page.locator('[data-webmcp-ready]').getAttribute('data-webmcp-ready')).toBe('true')

    const state = await page.evaluate(() => (window as any).__stackemicWebMCP)
    expect(state.supported).toBe(true)
    expect(state.toolNames).toEqual(['Echo.echo', 'Echo.wait'])
    expect(state.tools).toEqual(['Echo.echo', 'Echo.wait'])
    expect(state.tools).not.toContain('Echo.hidden')
    expect(state.tool).toMatchObject({
      name: 'Echo.echo',
      title: null,
      description: 'Invoke Echo.echo.',
    })
    expect(JSON.parse(state.tool.inputSchema)).toEqual({
      type: 'object',
      properties: { item_id: { type: 'string' }, message: { type: 'string' } },
      required: ['item_id', 'message'],
    })

    const result = await page.evaluate(async () => {
      const tools = await document.modelContext!.getTools()
      return document.modelContext!.executeTool(tools.find((tool: WebMCPTool) => tool.name === 'Echo.echo')!, { item_id: 'item-42', message: 'browser payload' })
    })
    expect(JSON.parse(result)).toEqual({ item_id: 'item-42', message: 'browser payload' })

    const [failedRequest, cancellation] = await Promise.all([
      page.waitForEvent('requestfailed', (candidate) => candidate.url().includes('cancel-42')),
      page.evaluate(async () => {
        const tools = await document.modelContext!.getTools()
        const tool = tools.find((candidate: WebMCPTool) => candidate.name === 'Echo.wait')!
        const controller = new AbortController()
        const pending = document.modelContext!.executeTool(tool, { item_id: 'cancel-42' }, { signal: controller.signal })
        setTimeout(() => controller.abort(), 250)
        try {
          await pending
          return { rejected: false }
        } catch (error) {
          return { rejected: true, name: error instanceof Error ? error.name : typeof error }
        }
      }),
    ])
    expect(failedRequest.method()).toBe('GET')
    expect(failedRequest.url()).toContain('/api/webmcp_echoes/wait/cancel-42')
    expect(failedRequest.failure()?.errorText).toBeTruthy()
    expect(cancellation).toEqual({ rejected: true, name: 'StackemicAbortError' })

    await page.evaluate(() => (window as any).__stackemicWebMCP.dispose())
    await expect.poll(() => page.evaluate(async () => (await document.modelContext!.getTools()).map((tool: WebMCPTool) => tool.name))).toEqual([])
    expect(browserErrors).toEqual([])
  })

})

test('native WebMCP integration (opt-in)', async ({ page }) => {
  test.skip(!native, 'Set STACKEMIC_WEBMCP_NATIVE=1 to require native WebMCP')
  await page.goto('/')
  const api = await page.evaluate(() => {
    const context = (document as any).modelContext
    return {
      secure: window.isSecureContext,
      originAgentCluster: window.originAgentCluster,
      context: Boolean(context),
      methods: ['registerTool', 'getTools', 'executeTool'].map((method) => typeof context?.[method]),
    }
  })
  expect(api.secure).toBe(true)
  expect(api.originAgentCluster).toBe(true)
  expect(api.context).toBe(true)
  expect(api.methods).toEqual(['function', 'function', 'function'])
  await expect.poll(() => page.locator('[data-webmcp-ready]').getAttribute('data-webmcp-ready')).toBe('true')
  const tools = await page.evaluate(async () => {
    const context = (document as any).modelContext
    return context.getTools().then((items: WebMCPTool[]) => items.map(({ name, title, description, inputSchema }) => ({ name, title, description, inputSchema })))
  })
  expect(tools.map((tool) => tool.name)).toEqual(['Echo.echo', 'Echo.wait'])
  expect(tools.map((tool) => tool.name)).not.toContain('Echo.hidden')
  const echoTool = tools.find((tool) => tool.name === 'Echo.echo')
  expect(echoTool).toMatchObject({
    name: 'Echo.echo',
    description: 'Invoke Echo.echo.',
  })
  const schema = typeof echoTool!.inputSchema === 'string'
    ? JSON.parse(echoTool!.inputSchema)
    : echoTool!.inputSchema
  expect(schema).toEqual({
      type: 'object',
      properties: { item_id: { type: 'string' }, message: { type: 'string' } },
      required: ['item_id', 'message'],
  })

  const result = await page.evaluate(async () => {
    const context = (document as any).modelContext
    const tool = (await context.getTools()).find((candidate: WebMCPTool) => candidate.name === 'Echo.echo')
    if (!tool) throw new Error('Native WebMCP did not expose Echo.echo')
    const input = { item_id: 'native-42', message: 'native payload' }
    return context.executeTool(tool, typeof tool.inputSchema === 'string' ? JSON.stringify(input) : input)
  })
  expect(typeof result === 'string' ? JSON.parse(result) : result).toEqual({ item_id: 'native-42', message: 'native payload' })

  await page.evaluate(() => (window as any).__stackemicWebMCP.dispose())
  await expect.poll(() => page.evaluate(async () => (await (document as any).modelContext.getTools()).map((tool: WebMCPTool) => tool.name))).toEqual([])
})
