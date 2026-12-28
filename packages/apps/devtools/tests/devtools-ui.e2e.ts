import { expect, test, type Page } from '@playwright/test'
import { getDemoArtifact } from '../src/mockArtifacts'

const EMPTY_VIEW_SURFACES = {
  primary_adapter_output: 'starlette',
  adapters: {
    starlette: {
      output_name: 'starlette',
      adapter_name: 'starlette',
      kind: 'asgi',
      is_primary: true,
      route_count: 0,
      visible_route_count: 0,
      exposure_count: 0,
      entity_count: 0,
      visible_entity_count: 0,
      transports: [],
      metadata: {},
    },
  },
  adapter_documents: {
    starlette: {
      version: 1,
      output_name: 'starlette',
      adapter_name: 'starlette',
      title: 'Starlette',
      description: '',
      status: 'unconfigured',
      catalog_scope: 'managed',
      packages: [],
      requirements: [],
      surfaces: [],
      entities: [],
    },
  },
  plugins: {},
  plugin_states: [],
  plugin_diagnostics: [],
  endpoint_exposure: {},
  route_endpoint_ids: {},
}

const EMPTY_ENDPOINT_SURFACES = {
  adapter_exposure: {},
  adapter_entity_ids: {},
}

const EMPTY_STACK_SURFACES = {
  plugin_application_ids: [],
}

async function expandNodeIfCollapsed(page: Page, nodeId: string) {
  const row = page.locator(`[data-node-id="${nodeId}"]`)
  await expect(row).toBeVisible()
  const isExpanded = await row.getAttribute('aria-expanded')
  if (isExpanded === 'false') {
    await row.locator('[slot="chevron"]').click({ force: true })
  }
}

async function selectDemoDataset(page: Page, datasetId: 'exhaustive') {
  const labels = {
    exhaustive: 'Exhaustive Scenarios',
  } as const

  const picker = page.getByTestId('source-picker-button')
  await expect(picker).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-testid="hidden-select-container"]')).toHaveCount(0)
  await picker.click()
  await page.getByRole('menuitem', { name: labels[datasetId] }).click()
}

async function mockSingleLiveProject(page: Page, overrides?: Partial<{
  source: 'live' | 'cache'
  instance_id: string
  project_key: string
  app_name: string
  display_name: string
  last_seen_at: string
  artifacts_etag: string | null
}>) {
  const project = {
    source: 'live',
    instance_id: 'demo-health:4242',
    project_key: 'demo-health',
    app_name: 'demo',
    display_name: 'demo-workspace',
    last_seen_at: '2026-04-02T11:00:00Z',
    ...overrides,
  }

  await page.route('**/stackemic/projects', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ projects: [project] }),
    })
  })

  return project
}

test('app graph tab shows complete configuration JSON and supports keyboard navigation', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await mockSingleLiveProject(page)
  const appGraph = {
    config_version: 2, generated_at: '2026-10-01T12:00:00Z', hash: 'full-config',
    models: {}, routes: [{ id: 'route-1', metadata: { exact: '<script>never execute</script>' } }],
    stacks: {}, interfaces: [{ name: 'custom-interface' }],
  }
  await page.route('**/stackemic/view?**', (route) => route.fulfill({
    json: { ...getDemoArtifact('exhaustive'), app_graph: appGraph },
  }))
  await page.goto('/')
  const explorer = page.getByRole('tab', { name: 'Explorer', exact: true })
  const adaptersTab = page.getByRole('tab', { name: 'Adapters', exact: true })
  const pluginsTab = page.getByRole('tab', { name: 'Plugins', exact: true })
  const graphTab = page.getByRole('tab', { name: 'Graph', exact: true })
  await explorer.focus()
  await page.keyboard.press('ArrowRight')
  await expect(adaptersTab).toBeFocused()
  await expect(adaptersTab).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowRight')
  await expect(pluginsTab).toBeFocused()
  await expect(pluginsTab).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowRight')
  await expect(graphTab).toBeFocused()
  await expect(graphTab).toHaveAttribute('aria-selected', 'true')
  const json = page.getByLabel('Full app graph JSON')
  await expect(json).toBeVisible()
  expect(JSON.parse((await json.textContent())!)).toEqual(appGraph)
  await expect(page.getByRole('tabpanel', { name: 'Explorer', exact: true })).toHaveCount(0)
  await page.keyboard.press('ArrowLeft')
  await expect(pluginsTab).toBeFocused()
  await expect(pluginsTab).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowLeft')
  await expect(adaptersTab).toBeFocused()
  await expect(adaptersTab).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowLeft')
  await expect(explorer).toBeFocused()
  await expect(explorer).toHaveAttribute('aria-selected', 'true')
  await expect(json).toHaveCount(0)
  await graphTab.click()
  await page.locator('[data-node-id="stack:demo_exhaustive:Billing"]').click()
  await expect(explorer).toHaveAttribute('aria-selected', 'true')
  expect(errors).toEqual([])
})

test('shows a cached project with its generation time when no runtime is live', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await mockSingleLiveProject(page, {
    source: 'cache',
    instance_id: 'cache:offline-app',
    project_key: 'offline-app',
    app_name: 'offline-app',
    display_name: 'offline-workspace',
    last_seen_at: '2026-10-02T14:51:56+00:00',
    artifacts_etag: '"cached-etag"',
  })
  const viewRequests: string[] = []
  await page.route('**/stackemic/view?**', (route) => {
    viewRequests.push(route.request().url())
    return route.fulfill({
      headers: { etag: '"cached-etag"', 'x-stackemic-source': 'cache' },
      json: getDemoArtifact('exhaustive'),
    })
  })
  await page.goto('/')

  await expect(page.getByTestId('source-picker-button')).toContainText('offline-app (offline-workspace, cached)')
  await expect(page.getByTestId('cached-source-notice')).toContainText('2026-10-02T14:51:56+00:00')
  await expect(page.getByText('Cached', { exact: true })).toBeVisible()
  await expect(page.locator('[data-node-id="stack:demo_exhaustive:Billing"]')).toBeVisible()
  const requested = new URL(viewRequests[0])
  expect(requested.searchParams.get('instance_id')).toBe('cache:offline-app')
  expect(requested.searchParams.get('project_key')).toBe('offline-app')
  expect(errors).toEqual([])
})

test('scrolls the whole left sidebar column instead of only the tree', async ({ page }) => {
  test.setTimeout(60_000)

  await page.setViewportSize({ width: 1280, height: 520 })
  await page.goto('/')
  await selectDemoDataset(page, 'exhaustive')
  await expect(page.locator('[data-node-id="stack:demo_exhaustive:Billing"]')).toBeVisible()

  const sidebar = page.locator('aside')
  const tree = page.getByLabel('Stack-first navigation')

  await expect(sidebar).toBeVisible()
  await expect(tree).toBeVisible()

  const metrics = await page.evaluate(() => {
    const aside = document.querySelector('aside')
    const navTree = document.querySelector('[aria-label="Stack-first navigation"]')
    if (!aside || !navTree) return null

    aside.scrollTop = 160

    return {
      asideOverflowY: getComputedStyle(aside).overflowY,
      treeOverflowY: getComputedStyle(navTree).overflowY,
      asideScrollTop: aside.scrollTop,
      asideClientHeight: aside.clientHeight,
      asideScrollHeight: aside.scrollHeight,
      treeClientHeight: navTree.clientHeight,
      treeScrollHeight: navTree.scrollHeight,
    }
  })

  expect(metrics).toBeTruthy()
  expect(metrics!.asideOverflowY).toBe('auto')
  expect(metrics!.treeOverflowY).not.toBe('auto')
  expect(metrics!.asideScrollHeight).toBeGreaterThan(metrics!.asideClientHeight)
  expect(metrics!.asideScrollTop).toBeGreaterThan(0)
  expect(metrics!.treeScrollHeight).toBe(metrics!.treeClientHeight)
})

test('resizes the left sidebar and persists the width', async ({ page }) => {
  test.setTimeout(60_000)

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  await selectDemoDataset(page, 'exhaustive')

  const sidebar = page.getByTestId('left-sidebar')
  const handle = page.getByTestId('sidebar-resize-handle')

  await expect(sidebar).toBeVisible()
  await expect(handle).toBeVisible()

  const initialWidth = await sidebar.evaluate((element) => element.getBoundingClientRect().width)
  const handleBox = await handle.boundingBox()
  if (!handleBox) throw new Error('Resize handle not found')

  await page.mouse.move(handleBox.x + handleBox.width / 2, handleBox.y + handleBox.height / 2)
  await page.mouse.down()
  await page.mouse.move(handleBox.x + handleBox.width / 2 + 96, handleBox.y + handleBox.height / 2, { steps: 8 })
  await page.mouse.up()

  const resizedWidth = await sidebar.evaluate((element) => element.getBoundingClientRect().width)
  expect(resizedWidth).toBeGreaterThan(initialWidth + 60)

  await page.reload()
  await selectDemoDataset(page, 'exhaustive')

  const persistedWidth = await sidebar.evaluate((element) => element.getBoundingClientRect().width)
  expect(Math.abs(persistedWidth - resizedWidth)).toBeLessThan(4)
})

test('supports auto/light/dark theme modes and persists the selection', async ({ page }) => {
  test.setTimeout(60_000)

  await page.goto('/')
  const themeGroup = page.getByTestId('theme-toggle-group')
  const autoMode = page.getByTestId('theme-mode-auto')
  const lightMode = page.getByTestId('theme-mode-light')
  const darkMode = page.getByTestId('theme-mode-dark')
  await expect(themeGroup).toBeVisible({ timeout: 30_000 })
  await expect(autoMode).toBeVisible({ timeout: 30_000 })
  await expect(lightMode).toBeVisible({ timeout: 30_000 })
  await expect(darkMode).toBeVisible({ timeout: 30_000 })

  await darkMode.click()
  await expect(darkMode).toHaveAttribute('data-selected', 'true')

  await expect
    .poll(async () => page.evaluate(() => document.documentElement.classList.contains('dark')))
    .toBe(true)

  await page.reload()
  await expect(themeGroup).toBeVisible({ timeout: 30_000 })
  await expect(darkMode).toHaveAttribute('data-selected', 'true')
  await expect
    .poll(async () => page.evaluate(() => document.documentElement.classList.contains('dark')))
    .toBe(true)

  await autoMode.click()
  await expect(autoMode).toHaveAttribute('data-selected', 'true')
  await expect.poll(async () => page.evaluate(() => {
    const systemPrefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches
    return document.documentElement.classList.contains('dark') === systemPrefersDark
  })).toBe(true)
})

for (const initialScroll of ['top', 'bottom'] as const) {
  test(`renders stack children and navigates between panels from sidebar ${initialScroll} without react-aria table errors`, async ({ page }) => {
    test.setTimeout(60_000)
    await page.setViewportSize({ width: 1280, height: 520 })

    const consoleErrors: string[] = []
    page.on('console', (message) => {
      if (message.type() === 'error') {
        consoleErrors.push(message.text())
      }
    })

    await page.goto('/')
    await selectDemoDataset(page, 'exhaustive')

    await expect(page.getByRole('heading', { name: 'Billing' })).toBeVisible()
    await page.locator('[data-node-id="stack:demo_exhaustive:Billing"]').click()
    await expect(page.locator('[data-node-id="model:demo_exhaustive:Billing"]')).toBeVisible()
    await expect(page.getByTestId('stack-path-shortcut:/api/invoices/create')).toBeVisible()
    const sidebarScrollBeforeShortcut = await page.getByTestId('left-sidebar').evaluate((sidebar, initialScroll) => {
      sidebar.scrollTop = initialScroll === 'top' ? 0 : sidebar.scrollHeight
      return sidebar.scrollTop
    }, initialScroll)
    if (initialScroll === 'bottom') expect(sidebarScrollBeforeShortcut).toBeGreaterThan(0)
    else expect(sidebarScrollBeforeShortcut).toBe(0)

    await page.getByTestId('stack-path-shortcut:/api/invoices/create').click()
    await expect(page.getByText('Method:')).toBeVisible()
    await expect(page.getByRole('heading', { name: '/api/invoices/create' })).toBeVisible()

    const selectedEndpointVisibility = await page.evaluate(() => {
      const sidebar = document.querySelector('[data-testid="left-sidebar"]')
      const selectedEndpointRow = document.querySelector('[data-node-id="endpoint:Billing.create_invoice"]')
      if (!sidebar || !selectedEndpointRow) return null
      const sidebarRect = sidebar.getBoundingClientRect()
      const rowRect = selectedEndpointRow.getBoundingClientRect()
      return {
        isVisible: rowRect.top >= sidebarRect.top && rowRect.bottom <= sidebarRect.bottom,
        sidebarTop: sidebarRect.top,
        sidebarBottom: sidebarRect.bottom,
        rowTop: rowRect.top,
        rowBottom: rowRect.bottom,
        targetScrollTop: Math.min(
          sidebar.scrollTop + rowRect.top - sidebarRect.top - sidebar.clientTop,
          sidebar.scrollHeight - sidebar.clientHeight,
        ),
        scrollTop: sidebar.scrollTop,
      }
    })

    expect(selectedEndpointVisibility).toBeTruthy()
    expect(selectedEndpointVisibility!.isVisible).toBe(true)
    // Align at the top when space permits; otherwise reach the scroll limit.
    expect(selectedEndpointVisibility!.scrollTop).toBeCloseTo(selectedEndpointVisibility!.targetScrollTop, 0)

    await page.locator('[data-node-id="model:demo_exhaustive:Billing"]').click()
    await expect(page.locator('[data-node-id="endpoint-group:demo_exhaustive:Billing:demo_exhaustive:Billing:/api/invoices/create"]')).toBeVisible()
    await expect(page.locator('[data-node-id="endpoint-group:demo_exhaustive:Billing:demo_exhaustive:Billing:/api/invoices/bulk_create"]')).toBeVisible()
    await expandNodeIfCollapsed(page, 'endpoint-group:demo_exhaustive:Billing:demo_exhaustive:Billing:/api/invoices/create')
    await expect(page.locator('[data-node-id="endpoint:Billing.create_invoice"]')).toBeVisible()

    const canonicalBadgeLeft = await page.evaluate(() => {
      const canonicalRow = document.querySelector('[data-node-id="endpoint:Billing.create_invoice"]')
      const canonicalBadge = canonicalRow?.querySelector('[data-testid="endpoint-method-badge-tree"]')
      return canonicalBadge?.getBoundingClientRect().left ?? null
    })

    await expandNodeIfCollapsed(page, 'endpoint-group:demo_exhaustive:Billing:demo_exhaustive:Billing:/api/invoices/bulk_create')
    await expect(page.locator('[data-node-id="endpoint:Billing.bulk_create_invoice"]')).toBeVisible()

    const treeMethodBadgeAlignment = await page.evaluate((canonicalLeft) => {
      if (typeof canonicalLeft !== 'number') return null
      const variantRow = document.querySelector('[data-node-id="endpoint:Billing.bulk_create_invoice"]')
      const variantBadge = variantRow?.querySelector('[data-testid="endpoint-method-badge-tree"]')
      if (!variantBadge) return null
      const variantLeft = variantBadge.getBoundingClientRect().left
      return { canonicalLeft, variantLeft, delta: Math.abs(canonicalLeft - variantLeft) }
    }, canonicalBadgeLeft)

    expect(treeMethodBadgeAlignment).toBeTruthy()
    expect(treeMethodBadgeAlignment!.delta).toBeLessThan(1)

    await expect(page.getByRole('heading', { name: 'Billing', level: 2 })).toBeVisible()
    await expect(page.getByText('Table')).toBeVisible()
    await expect(page.getByText('billings')).toBeVisible()
    await expect(page.getByText('Billing.get_invoice')).toBeVisible()
    await expect(page.getByText('Billing.create_invoice')).toBeVisible()
    await expandNodeIfCollapsed(page, 'endpoint-group:demo_exhaustive:Billing:demo_exhaustive:Billing:/api/invoices/create')
    await expect(page.locator('[data-node-id="endpoint:Billing.create_invoice"]')).toBeVisible()

    await page.locator('[data-node-id="endpoint:Billing.create_invoice"]').click()
    await expect(page.getByText('Stack:')).toBeVisible()
    await expect(page.getByText('Method:')).toBeVisible()

    expect(consoleErrors).not.toEqual(
      expect.arrayContaining([
        expect.stringContaining('A table must have at least one Column with the isRowHeader prop set to true'),
      ]),
    )
  })
}

test('renders stack-owned endpoint list from canonical V5 middleware payload', async ({ page }) => {
  test.setTimeout(60_000)

  await mockSingleLiveProject(page)
  await page.route('**/stackemic/view*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ...getDemoArtifact('exhaustive'),
        version: 5,
        generated_at: new Date().toISOString(),
        source_artifacts_version: 3,
        app_graph: getDemoArtifact('exhaustive').app_graph,
        applications: {},
        ...EMPTY_VIEW_SURFACES,
        endpoints: {
          Health: {
            id: 'Health',
            method: 'GET',
            path: '/api/health',
            summary: 'Health',
            description: null,
            tags: [],
            request_schema_resolved: null,
            response_schema_resolved: { type: 'object', properties: { ok: { type: 'boolean' } } },
            stack_id: 'demo:Health',
            method_name: 'get',
            model_id: 'demo:Health',
            ...EMPTY_ENDPOINT_SURFACES,
            snippets: {
              javascript: "import { Health } from 'stackemic'\n\nawait Health.get();",
              python: 'from demo import Health\n\nHealth.get()',
            },
          },
        },
        route_endpoint_ids: { Health: 'Health' },
        endpoint_exposure: { Health: {} },
        models: {
          'demo:Health': {
            id: 'demo:Health',
            name: 'Health',
            summary: null,
            description: null,
            module: 'demo',
            table_name: 'health',
            kind: 'model',
            fields: [],
            indexes: [],
            enums: {},
            namespaces: {},
            routes: {},
            schemas: { input: {}, output: {} },
            stack_ids: ['demo:Health'],
            endpoint_ids: ['Health'],
          },
        },
        stacks: {
          'demo:Health': {
            id: 'demo:Health',
            export_name: 'Health',
            summary: null,
            description: null,
            module: 'demo',
            method_count: 1,
            primary_model_id: 'demo:Health',
            model_ids: ['demo:Health'],
            ...EMPTY_STACK_SURFACES,
            endpoint_ids: ['Health'],
          },
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Health' })).toBeVisible()
  await expect(page.getByText('Primary model')).toBeVisible()
  await expect(page.getByText('demo:Health')).toBeVisible()
  await expect(page.locator('[data-node-id="stack:demo:Health"]')).toBeVisible()
  await expect(page.locator('[data-node-id="model:demo:Health"]')).toBeVisible()
})

test('keeps same-path routes separated when ownership buckets differ', async ({ page }) => {
  test.setTimeout(60_000)

  await mockSingleLiveProject(page)
  await page.route('**/stackemic/view*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ...getDemoArtifact('exhaustive'),
        version: 5,
        generated_at: new Date().toISOString(),
        source_artifacts_version: 3,
        app_graph: getDemoArtifact('exhaustive').app_graph,
        applications: {},
        ...EMPTY_VIEW_SURFACES,
        endpoints: {
          HealthGet: {
            id: 'HealthGet',
            method: 'GET',
            path: '/api/health',
            summary: 'Health get',
            description: null,
            tags: [],
            request_schema_resolved: null,
            response_schema_resolved: { type: 'object', properties: { ok: { type: 'boolean' } } },
            stack_id: 'demo:Health',
            method_name: 'get',
            model_id: 'demo:Health',
            ...EMPTY_ENDPOINT_SURFACES,
            snippets: {
              javascript: "import { Health } from 'stackemic'\n\nawait Health.get();",
              python: 'from demo import Health\n\nHealth.get()',
            },
          },
          HealthPost: {
            id: 'HealthPost',
            method: 'POST',
            path: '/api/health',
            summary: 'Health post',
            description: null,
            tags: [],
            request_schema_resolved: null,
            response_schema_resolved: { type: 'object', properties: { ok: { type: 'boolean' } } },
            stack_id: 'demo:Health',
            method_name: 'post',
            model_id: 'demo:Other',
            ...EMPTY_ENDPOINT_SURFACES,
            snippets: {
              javascript: "import { Health } from 'stackemic'\n\nawait Health.post();",
              python: 'from demo import Health\n\nHealth.post()',
            },
          },
        },
        route_endpoint_ids: { HealthGet: 'HealthGet', HealthPost: 'HealthPost' },
        endpoint_exposure: { HealthGet: {}, HealthPost: {} },
        models: {
          'demo:Health': {
            id: 'demo:Health',
            name: 'Health',
            summary: null,
            description: null,
            module: 'demo',
            table_name: 'health',
            kind: 'model',
            fields: [],
            indexes: [],
            enums: {},
            namespaces: {},
            routes: {},
            schemas: { input: {}, output: {} },
            stack_ids: ['demo:Health'],
            endpoint_ids: ['HealthGet'],
          },
        },
        stacks: {
          'demo:Health': {
            id: 'demo:Health',
            export_name: 'Health',
            summary: null,
            description: null,
            module: 'demo',
            method_count: 2,
            primary_model_id: 'demo:Health',
            model_ids: ['demo:Health'],
            ...EMPTY_STACK_SURFACES,
            endpoint_ids: ['HealthGet', 'HealthPost'],
          },
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.locator('[data-node-id="stack:demo:Health"]')).toBeVisible()
  await expect(page.locator('[data-node-id="model:demo:Health"]')).toBeVisible()
  const stackPathShortcuts = page.getByTestId('stack-path-shortcut:/api/health')
  await expect(stackPathShortcuts).toHaveCount(2)
  await expect(stackPathShortcuts.first()).toContainText('Health get')
  await expect(stackPathShortcuts.nth(1)).toContainText('Health post')

  await stackPathShortcuts.nth(1).click()
  await expect(page.locator('[data-node-id="endpoint:HealthPost"]')).toBeVisible()

  await page.locator('[data-node-id="stack:demo:Health"]').click()
  await page.getByTestId('stack-path-shortcut:/api/health').first().click()
  await expect(page.locator('[data-node-id="endpoint:HealthGet"]')).toBeVisible()

  await page.locator('[data-node-id="model:demo:Health"]').click()
  await expect(page.getByText('Related endpoints')).toBeVisible()
  await expect(page.getByText('HealthGet')).toBeVisible()
  await expect(page.getByText('HealthPost')).toHaveCount(0)
})

test('keeps the last good sidebar payload visible when a fresh refresh fails', async ({ page }) => {
  test.setTimeout(60_000)

  const project = await mockSingleLiveProject(page, { artifacts_etag: '"v1"' })
  let requestCount = 0
  await page.route('**/stackemic/view*', async (route) => {
    requestCount += 1
    if (requestCount === 1) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          version: 5,
          generated_at: new Date().toISOString(),
          source_artifacts_version: 3,
          app_graph: getDemoArtifact('exhaustive').app_graph,
          applications: {},
          ...EMPTY_VIEW_SURFACES,
          endpoints: {
            Health: {
              id: 'Health',
              method: 'GET',
              path: '/api/health',
              summary: 'Health',
              description: null,
              tags: [],
              request_schema_resolved: null,
              response_schema_resolved: { type: 'object', properties: { ok: { type: 'boolean' } } },
              stack_id: 'demo:Health',
              method_name: 'get',
              model_id: 'demo:Health',
              ...EMPTY_ENDPOINT_SURFACES,
              snippets: {
                javascript: "import { Health } from 'stackemic'\n\nawait Health.get();",
                python: 'from demo import Health\n\nHealth.get()',
              },
            },
          },
          route_endpoint_ids: { Health: 'Health' },
          endpoint_exposure: { Health: {} },
          models: {
            'demo:Health': {
              id: 'demo:Health',
              name: 'Health',
              summary: null,
              description: null,
              module: 'demo',
              table_name: 'health',
              kind: 'model',
              fields: [],
              indexes: [],
              enums: {},
              namespaces: {},
              routes: {},
              schemas: { input: {}, output: {} },
              stack_ids: ['demo:Health'],
              endpoint_ids: ['Health'],
            },
          },
          stacks: {
            'demo:Health': {
              id: 'demo:Health',
              export_name: 'Health',
              summary: null,
              description: null,
              module: 'demo',
              method_count: 1,
              primary_model_id: 'demo:Health',
              model_ids: ['demo:Health'],
              ...EMPTY_STACK_SURFACES,
              endpoint_ids: ['Health'],
            },
          },
        }),
      })
      return
    }

    await route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ error: 'boom' }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Health' })).toBeVisible()
  await expect(page.locator('[data-node-id="stack:demo:Health"]')).toBeVisible()
  await expect(page.locator('[data-node-id="model:demo:Health"]')).toBeVisible()

  project.artifacts_etag = '"v2"'
  await page.waitForTimeout(10_500)

  await expect(page.getByText('Refresh error')).toBeVisible()
  await expect(page.locator('[data-node-id="stack:demo:Health"]')).toBeVisible()
  await expect(page.locator('[data-node-id="model:demo:Health"]')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Health' })).toBeVisible()
})

for (const etag of [null, '"shared"'] as const) {
  test(`switches between live projects with ${etag ? 'identical' : 'absent'} ETags`, async ({ page }) => {
    test.setTimeout(60_000)

    const liveProjects = [
      {
        source: 'live',
        instance_id: 'alpha-1234:5001',
        project_key: 'alpha-1234',
        app_name: 'alpha-service',
        display_name: 'Alpha',
        last_seen_at: new Date().toISOString(),
      },
      {
        source: 'live',
        instance_id: 'bravo-5678:5002',
        project_key: 'bravo-5678',
        app_name: 'bravo-service',
        display_name: 'Bravo',
        last_seen_at: new Date().toISOString(),
      },
    ]

    await page.route('**/stackemic/projects', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ projects: liveProjects }),
      })
    })

    await page.route('**/stackemic/view*', async (route) => {
      const requestUrl = new URL(route.request().url())
      const instanceId = requestUrl.searchParams.get('instance_id')
      const responseBody = instanceId === 'alpha-1234:5001'
        ? {
            version: 5,
            generated_at: new Date().toISOString(),
            source_artifacts_version: 3,
            ...EMPTY_VIEW_SURFACES,
            endpoints: {
              HealthAlpha: {
                id: 'HealthAlpha',
                method: 'GET',
                path: '/health',
                summary: 'Health',
                description: null,
                tags: [],
                request_schema_resolved: null,
                response_schema_resolved: { type: 'object', properties: { ok: { type: 'boolean' } } },
                stack_id: 'demo:HealthAlpha',
                method_name: 'health',
                model_id: 'demo:HealthAlpha',
                ...EMPTY_ENDPOINT_SURFACES,
                snippets: {
                  javascript: "import { Health } from 'stackemic'\n\nawait Health.get();",
                  python: 'from demo import Health\n\nHealth.get()',
                },
              },
            },
            route_endpoint_ids: { HealthAlpha: 'HealthAlpha' },
            endpoint_exposure: { HealthAlpha: {} },
            models: {
              'demo:HealthAlpha': {
                id: 'demo:HealthAlpha',
                name: 'HealthAlpha',
                summary: null,
                description: null,
                module: 'demo',
                table_name: 'health_alpha',
                kind: 'model',
                fields: [],
                indexes: [],
                enums: {},
                namespaces: {},
                routes: {},
                schemas: { input: {}, output: {} },
                stack_ids: ['demo:HealthAlpha'],
                endpoint_ids: ['HealthAlpha'],
              },
            },
            stacks: {
              'demo:HealthAlpha': {
                id: 'demo:HealthAlpha',
                export_name: 'HealthAlpha',
                summary: null,
                description: null,
                module: 'demo',
                method_count: 1,
                primary_model_id: 'demo:HealthAlpha',
                model_ids: ['demo:HealthAlpha'],
                ...EMPTY_STACK_SURFACES,
                endpoint_ids: ['HealthAlpha'],
              },
            },
          }
        : {
            version: 5,
            generated_at: new Date().toISOString(),
            source_artifacts_version: 3,
            ...EMPTY_VIEW_SURFACES,
            endpoints: {
              HealthBravo: {
                id: 'HealthBravo',
                method: 'GET',
                path: '/health',
                summary: 'Health',
                description: null,
                tags: [],
                request_schema_resolved: null,
                response_schema_resolved: { type: 'object', properties: { ok: { type: 'boolean' } } },
                stack_id: 'demo:HealthBravo',
                method_name: 'health',
                model_id: 'demo:HealthBravo',
                ...EMPTY_ENDPOINT_SURFACES,
                snippets: {
                  javascript: "import { Health } from 'stackemic'\n\nawait Health.get();",
                  python: 'from demo import Health\n\nHealth.get()',
                },
              },
            },
            route_endpoint_ids: { HealthBravo: 'HealthBravo' },
            endpoint_exposure: { HealthBravo: {} },
            models: {
              'demo:HealthBravo': {
                id: 'demo:HealthBravo',
                name: 'HealthBravo',
                summary: null,
                description: null,
                module: 'demo',
                table_name: 'health_bravo',
                kind: 'model',
                fields: [],
                indexes: [],
                enums: {},
                namespaces: {},
                routes: {},
                schemas: { input: {}, output: {} },
                stack_ids: ['demo:HealthBravo'],
                endpoint_ids: ['HealthBravo'],
              },
            },
            stacks: {
              'demo:HealthBravo': {
                id: 'demo:HealthBravo',
                export_name: 'HealthBravo',
                summary: null,
                description: null,
                module: 'demo',
                method_count: 1,
                primary_model_id: 'demo:HealthBravo',
                model_ids: ['demo:HealthBravo'],
                ...EMPTY_STACK_SURFACES,
                endpoint_ids: ['HealthBravo'],
              },
            },
          }

      if (!instanceId) {
        await route.fulfill({
          status: 404,
          contentType: 'application/json',
          body: JSON.stringify({ error: 'missing instance_id' }),
        })
        return
      }

      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        headers: etag ? { ETag: etag } : {},
        body: JSON.stringify({
          ...responseBody,
          applications: {},
          app_graph: { config_version: 2, hash: instanceId, models: {}, routes: [], stacks: {}, interfaces: [] },
        }),
      })
    })

    await page.goto('/')

    const selectedRuntimeButton = page.getByTestId('source-picker-button')
    await expect(selectedRuntimeButton).toBeVisible({ timeout: 10_000 })

    await expect(page.locator('[data-node-id="model:demo:HealthAlpha"]')).toBeVisible()
    await page.getByRole('tab', { name: 'Graph', exact: true }).click()
    const graph = page.getByLabel('Full app graph JSON')
    await expect(graph).toContainText('alpha-1234:5001')
    await selectedRuntimeButton.click()
    await page.getByRole('menuitem', { name: 'Bravo' }).click()

    await expect(page.locator('[data-node-id="model:demo:HealthBravo"]')).toBeVisible()
    await expect(page.locator('[data-node-id="model:demo:HealthAlpha"]')).toHaveCount(0)
    const explorer = page.getByRole('tab', { name: 'Explorer', exact: true })
    await expect(explorer).toHaveAttribute('aria-selected', 'true')
    await page.getByRole('tab', { name: 'Graph', exact: true }).click()
    await expect(graph).toContainText('bravo-5678:5002')
    await expect(graph).not.toContainText('alpha-1234:5001')
    await page.locator('[data-node-id="model:demo:HealthBravo"]').click()
    await expect(page.getByText('health_bravo', { exact: true })).toBeVisible()
  })
}
