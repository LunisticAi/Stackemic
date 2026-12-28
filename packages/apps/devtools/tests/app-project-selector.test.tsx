import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createRoot, type Root } from 'react-dom/client'
import { act } from 'react'

import App from '../src/App'
import { getDemoArtifact } from '../src/mockArtifacts'

vi.mock('../src/useProjects', () => ({
  useProjects: vi.fn(() => ({ projects: [], loading: false })),
}))

vi.mock('../src/useArtifacts', () => ({
  useArtifacts: vi.fn(() => [null, vi.fn(), null]),
}))

describe('project selector flow', () => {
  let container: HTMLDivElement
  let root: Root

  beforeEach(async () => {
    ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    HTMLElement.prototype.scrollIntoView = vi.fn()
    const css = (globalThis as typeof globalThis & { CSS?: { escape?: (value: string) => string } }).CSS
    if (!css?.escape) {
      Object.defineProperty(globalThis, 'CSS', {
        configurable: true,
        value: { ...css, escape: (value: string) => value.replace(/[^a-zA-Z0-9_-]/g, '\\$&') },
      })
    }
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      value: vi.fn().mockImplementation(() => ({
        matches: false,
        media: '',
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    })
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)
    vi.clearAllMocks()
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({ projects: [], loading: false })
    vi.mocked(useArtifacts).mockReturnValue([null, vi.fn(), null])
  })

  afterEach(() => {
    act(() => {
      root.unmount()
    })
    container.remove()
    vi.restoreAllMocks()
  })

  it('renders live projects from polling source with instance_id-driven picker items', async () => {
    const { useProjects } = await import('../src/useProjects')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        {
          source: 'live',
          instance_id: 'inst-1',
          project_key: 'project-key',
          app_name: 'demo-app',
          display_name: 'Demo App',
          last_seen_at: new Date().toISOString(),
        },
      ],
      loading: false,
    })
    await act(async () => {
      root.render(<App />)
    })
    const sourceButton = container.querySelector('[data-testid="source-picker-button"]')
    expect(sourceButton).toBeTruthy()
    expect(sourceButton?.textContent).toContain('Demo App')
  })

  it('passes project_key with live runtime artifact requests', async () => {
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        {
          source: 'live',
          instance_id: 'inst-1',
          project_key: 'project-key',
          app_name: 'demo-app',
          display_name: 'Demo App',
          last_seen_at: new Date().toISOString(),
        },
      ],
      loading: false,
    })

    await act(async () => {
      root.render(<App />)
    })

    const sourceUrl = vi
      .mocked(useArtifacts)
      .mock.calls.map(([source]) => source)
      .find((source): source is string => typeof source === 'string' && source.includes('/stackemic/view?'))
    expect(sourceUrl).toBeTruthy()
    const parsed = new URL(sourceUrl!, window.location.origin)
    expect(parsed.searchParams.get('instance_id')).toBe('inst-1')
    expect(parsed.searchParams.get('project_key')).toBe('project-key')
  })

  it('selects a cached project when no runtime is live and explains the cached source', async () => {
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        {
          source: 'cache',
          instance_id: 'cache:offline-app',
          project_key: 'offline-app',
          app_name: 'offline-app',
          display_name: 'offline-workspace',
          last_seen_at: '2026-10-02T14:51:56+00:00',
          artifacts_etag: '"cached-etag"',
          artifacts_updated_at: '2026-10-02T14:51:56+00:00',
        },
      ],
      loading: false,
    })
    vi.mocked(useArtifacts).mockReturnValue([getDemoArtifact('exhaustive'), vi.fn(), { loading: false, error: null, runtimeOrigin: null }])

    await act(async () => {
      root.render(<App />)
    })

    const sourceButton = container.querySelector('[data-testid="source-picker-button"]')
    expect(sourceButton?.textContent).toContain('offline-app (offline-workspace, cached)')
    expect(container.textContent).toContain('Cached')
    const notice = container.querySelector('[data-testid="cached-source-notice"]')
    expect(notice?.textContent).toContain('2026-10-02T14:51:56+00:00')
    const sourceUrl = vi
      .mocked(useArtifacts)
      .mock.calls.map(([source]) => source)
      .find((source): source is string => typeof source === 'string' && source.includes('/stackemic/view?'))
    const parsed = new URL(sourceUrl!, window.location.origin)
    expect(parsed.searchParams.get('instance_id')).toBe('cache:offline-app')
    expect(parsed.searchParams.get('project_key')).toBe('offline-app')
  })

  it('does not show the cached notice for live runtimes', async () => {
    const { useProjects } = await import('../src/useProjects')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        {
          source: 'live',
          instance_id: 'inst-1',
          project_key: 'project-key',
          app_name: 'demo-app',
          display_name: 'Demo App',
          last_seen_at: new Date().toISOString(),
        },
      ],
      loading: false,
    })
    await act(async () => {
      root.render(<App />)
    })
    expect(container.querySelector('[data-testid="cached-source-notice"]')).toBeNull()
    expect(container.textContent).not.toContain('(cached)')
  })

  it('clears artifacts/watch UI when no project is selected', async () => {
    await act(async () => {
      root.render(<App />)
    })
    expect(container.textContent).toContain('Waiting for a project to be selected.')
  })

  it('shows an unavailable state, not the empty selection, when the selected project fails', async () => {
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        {
          source: 'live',
          instance_id: 'inst-failed',
          project_key: 'project-failed',
          app_name: 'failed-app',
          display_name: 'Failed App',
          last_seen_at: new Date().toISOString(),
        },
      ],
      loading: false,
    })
    vi.mocked(useArtifacts).mockReturnValue([null, vi.fn(), { loading: false, error: '404 Not Found' }])

    await act(async () => {
      root.render(<App />)
    })

    expect(container.textContent).toContain('Refresh error')
    expect(container.textContent).not.toContain('Waiting for a project to be selected.')
    const unavailable = container.querySelector('[data-testid="sidebar-unavailable-state"]')
    expect(unavailable?.textContent).toContain('Project data unavailable')
  })

  it('renders a loading screen while live runtime data initializes', async () => {
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        {
          source: 'live',
          instance_id: 'inst-loading',
          project_key: 'project-loading',
          app_name: 'loading-app',
          display_name: 'Loading App',
          last_seen_at: new Date().toISOString(),
        },
      ],
      loading: false,
    })
    vi.mocked(useArtifacts).mockReturnValue([null, vi.fn(), { loading: true, error: null }])

    await act(async () => {
      root.render(<App />)
    })

    expect(container.querySelector('[data-testid="main-loading-state"]')).toBeTruthy()
    expect(container.querySelector('[data-testid="sidebar-loading-state"]')).toBeTruthy()
    expect(container.textContent).toContain('Loading project data')
  })

  it('renders a loading screen while discovering projects', async () => {
    const { useProjects } = await import('../src/useProjects')
    vi.mocked(useProjects).mockReturnValue({ projects: [], loading: true })

    await act(async () => {
      root.render(<App />)
    })

    expect(container.querySelector('[data-testid="main-loading-state"]')).toBeTruthy()
    expect(container.textContent).toContain('Discovering projects')
  })

  it('keeps polling behavior centralized in hook layers (no duplicate selector fetch path)', async () => {
    const { useProjects } = await import('../src/useProjects')
    await act(async () => {
      root.render(<App />)
    })
    expect(vi.mocked(useProjects).mock.calls.length).toBeGreaterThan(0)
  })

  it('uses one unified source picker and no separate runtime status picker labels', async () => {
    await act(async () => {
      root.render(<App />)
    })
    expect(container.querySelector('[data-testid="source-picker-button"]')).toBeTruthy()
    expect(container.textContent).not.toContain('Live runtime active')
    expect(container.textContent).not.toContain('Demo dataset active')
  })

  it('shows the complete graph in a tab and updates it when the source changes', async () => {
    const { useArtifacts } = await import('../src/useArtifacts')
    const graph = {
      ...getDemoArtifact('exhaustive'),
      endpoints: {}, models: {}, stacks: {},
      app_graph: {
        config_version: 2, hash: 'first', generated_at: '2026-10-01T10:00:00Z',
        models: {}, routes: [], stacks: {}, interfaces: [],
        extra: { nested: ['<script>untrusted</script>', null, false, 0] },
      },
    }
    vi.mocked(useArtifacts).mockReturnValue([graph, vi.fn(), null])
    await act(async () => { root.render(<App />) })

    const tabs = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
    const graphTab = tabs.find((tab) => tab.textContent === 'Graph')
    expect(graphTab).toBeTruthy()
    expect(container.querySelector('[aria-label="Full app graph JSON"]')).toBeNull()
    await act(async () => { graphTab!.click() })

    const readGraph = () => container.querySelector('[aria-label="Full app graph JSON"]')?.textContent
    expect(JSON.parse(readGraph()!)).toEqual(graph.app_graph)
    expect(container.querySelector('script')).toBeNull()
    expect(graphTab?.getAttribute('aria-selected')).toBe('true')

    const replacement = { ...graph, app_graph: { ...graph.app_graph, hash: 'second', extra: { nested: [] } } }
    vi.mocked(useArtifacts).mockReturnValue([replacement, vi.fn(), null])
    await act(async () => { root.render(<App />) })
    expect(JSON.parse(readGraph()!)).toEqual(replacement.app_graph)

    vi.mocked(useArtifacts).mockReturnValue([null, vi.fn(), { loading: true }])
    await act(async () => { root.render(<App />) })
    expect(readGraph()).toBeUndefined()
    expect(container.textContent).not.toContain('untrusted')
  })

  it('does not substitute the compiled view when an app graph is unavailable', async () => {
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useArtifacts).mockReturnValue([null, vi.fn(), null])
    await act(async () => { root.render(<App />) })
    const graphTab = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
      .find((tab) => tab.textContent === 'Graph')
    expect(graphTab).toBeTruthy()
    await act(async () => { graphTab!.click() })
    expect(container.textContent).toContain('App configuration graph unavailable')
    expect(container.querySelector('[aria-label="Full app graph JSON"]')).toBeNull()
  })

  it('adds Adapters tab and returns to Explorer when sidebar node is clicked again', async () => {
    const { useArtifacts } = await import('../src/useArtifacts')
    const view = {
      ...getDemoArtifact('exhaustive'),
      adapter_documents: {
        zeta: { version: 1, output_name: 'zeta', adapter_name: 'adapter', title: 'Zeta', description: '', status: 'configured', catalog_scope: 'managed', packages: [], requirements: [], surfaces: [], entities: [] },
        alpha: { version: 1, output_name: 'alpha', adapter_name: 'adapter', title: 'Alpha', description: '', status: 'configured', catalog_scope: 'managed', packages: [], requirements: [], surfaces: [], entities: [] },
      },
    }
    vi.mocked(useArtifacts).mockReturnValue([view as never, vi.fn(), null])
    await act(async () => { root.render(<App />) })

    const getTab = (label: string) => Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
      .find((tab) => tab.textContent === label)
    const adaptersTab = getTab('Adapters')
    expect(getTab('Explorer')).toBeTruthy()
    expect(adaptersTab).toBeTruthy()
    expect(getTab('Graph')).toBeTruthy()
    const explorerTab = getTab('Explorer')!
    await act(async () => {
      explorerTab.focus()
      explorerTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    })
    expect(adaptersTab?.getAttribute('aria-selected')).toBe('true')
    expect(container.textContent).toContain('Alpha')

    const treeItem = container.querySelector<HTMLElement>('[data-node-id]')
    expect(treeItem).toBeTruthy()
    await act(async () => { treeItem!.click() })
    expect(getTab('Explorer')?.getAttribute('aria-selected')).toBe('true')
  })

  function pluginState(identity: string, status: 'ready' | 'failed') {
    return {
      identity,
      scope: { kind: 'app' as const, id: 'app', name: 'app', stack_name: null },
      status,
      source: 'installed' as const,
      distribution: `stackemic-${identity}`,
      entry_point: null,
      reason: `${identity} is ${status}`,
      plugin: null,
    }
  }

  const tabLabels = () => Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]')).map((tab) => tab.textContent)
  const tabByLabel = (label: string) => Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
    .find((tab) => tab.textContent === label)

  it('shows plugin states in a Plugins tab after Adapters and not in the sidebar', async () => {
    const { useArtifacts } = await import('../src/useArtifacts')
    const view = { ...getDemoArtifact('exhaustive'), plugin_states: [pluginState('auth', 'ready')], plugin_diagnostics: [] }
    vi.mocked(useArtifacts).mockReturnValue([view, vi.fn(), null])
    await act(async () => { root.render(<App />) })

    expect(tabLabels()).toEqual(['Explorer', 'Adapters', 'Plugins', 'Graph'])
    const sidebar = container.querySelector('[data-testid="left-sidebar"]')
    expect(sidebar?.textContent).not.toContain('Availability and warnings')
    expect(container.querySelector('[data-testid="plugin-warnings-chip"]')).toBeNull()

    await act(async () => { tabByLabel('Plugins')!.click() })
    expect(tabByLabel('Plugins')?.getAttribute('aria-selected')).toBe('true')
    expect(container.textContent).toContain('auth is ready')
  })

  it('opens the Plugins tab from the sidebar warning chip', async () => {
    const { useArtifacts } = await import('../src/useArtifacts')
    const view = {
      ...getDemoArtifact('exhaustive'),
      plugin_states: [pluginState('auth', 'ready'), pluginState('cache', 'failed')],
      plugin_diagnostics: [],
    }
    vi.mocked(useArtifacts).mockReturnValue([view, vi.fn(), null])
    await act(async () => { root.render(<App />) })

    const chip = container.querySelector<HTMLElement>('[data-testid="plugin-warnings-chip"]')
    expect(chip?.textContent).toBe('1 plugin warning')
    await act(async () => { chip!.click() })

    expect(tabByLabel('Plugins')?.getAttribute('aria-selected')).toBe('true')
    expect(container.textContent).toContain('cache is failed')
  })

  it('resets the Plugins filter when the user changes runtime source', async () => {
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        { source: 'live', instance_id: 'runtime-a', project_key: 'project-a', app_name: 'app-a', display_name: 'Runtime A', last_seen_at: new Date().toISOString() },
        { source: 'live', instance_id: 'runtime-b', project_key: 'project-b', app_name: 'app-b', display_name: 'Runtime B', last_seen_at: new Date().toISOString() },
      ], loading: false,
    })
    const view = { ...getDemoArtifact('exhaustive'), plugin_states: [pluginState('auth', 'ready')], plugin_diagnostics: [] }
    vi.mocked(useArtifacts).mockReturnValue([view, vi.fn(), null])
    await act(async () => { root.render(<App />) })

    await act(async () => { tabByLabel('Plugins')!.click() })
    const hideReady = () => container.querySelector<HTMLElement>('[data-testid="plugin-hide-ready"]')
    await act(async () => { hideReady()!.click() })
    expect(hideReady()?.getAttribute('aria-pressed')).toBe('true')

    await act(async () => { container.querySelector<HTMLButtonElement>('[data-testid="source-picker-button"]')!.click() })
    const runtimeB = Array.from(document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')).find((item) => item.textContent?.includes('Runtime B'))
    await act(async () => { runtimeB!.click() })
    await act(async () => { tabByLabel('Plugins')!.click() })

    expect(hideReady()?.getAttribute('aria-pressed')).toBe('false')
  })

  it('does not scroll the navigation tree to the automatic initial selection', async () => {
    const scrollIntoView = vi.spyOn(HTMLElement.prototype, 'scrollIntoView')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useArtifacts).mockReturnValue([getDemoArtifact('exhaustive'), vi.fn(), null])

    await act(async () => { root.render(<App />) })

    expect(container.querySelector('[data-selected="true"][data-node-id]')).toBeTruthy()
    expect(scrollIntoView).not.toHaveBeenCalled()
  })

  it('keeps the sidebar at its top when the user changes runtime source', async () => {
    const scrollIntoView = vi.spyOn(HTMLElement.prototype, 'scrollIntoView')
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        { source: 'live', instance_id: 'runtime-a', project_key: 'project-a', app_name: 'app-a', display_name: 'Runtime A', last_seen_at: new Date().toISOString() },
        { source: 'live', instance_id: 'runtime-b', project_key: 'project-b', app_name: 'app-b', display_name: 'Runtime B', last_seen_at: new Date().toISOString() },
      ], loading: false,
    })
    vi.mocked(useArtifacts).mockReturnValue([getDemoArtifact('exhaustive'), vi.fn(), null])
    await act(async () => { root.render(<App />) })

    const sidebar = container.querySelector<HTMLElement>('[data-testid="left-sidebar"]')!
    sidebar.scrollTop = 480
    await act(async () => { container.querySelector<HTMLButtonElement>('[data-testid="source-picker-button"]')!.click() })
    const runtimeB = Array.from(document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')).find((item) => item.textContent?.includes('Runtime B'))
    await act(async () => { runtimeB!.click() })

    expect(sidebar.scrollTop).toBe(0)
    expect(scrollIntoView).not.toHaveBeenCalled()
  })

  it('scrolls the navigation tree to a node opened from a stack panel shortcut', async () => {
    const scrollIntoView = vi.spyOn(HTMLElement.prototype, 'scrollIntoView')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useArtifacts).mockReturnValue([getDemoArtifact('exhaustive'), vi.fn(), null])
    await act(async () => { root.render(<App />) })

    const shortcut = container.querySelector<HTMLButtonElement>('[data-testid^="stack-path-shortcut:"]')
    expect(shortcut).toBeTruthy()
    await act(async () => { shortcut!.click() })

    expect(scrollIntoView).toHaveBeenCalled()
  })

  it('resolves adapter transport links from live watch runtime origin', async () => {
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [{
        source: 'live', instance_id: 'runtime-origin', project_key: 'origin-project', app_name: 'origin-app',
        display_name: 'Origin runtime', last_seen_at: new Date().toISOString(),
      }],
      loading: false,
    })
    const view = {
      ...getDemoArtifact('exhaustive'),
      adapter_documents: {
        alpha: {
          version: 1, output_name: 'alpha', adapter_name: 'adapter', title: 'Alpha', description: '',
          status: 'configured', catalog_scope: 'managed', packages: [], requirements: [], entities: [],
          surfaces: [{ id: 'alpha:server', name: 'server', interface: 'http', description: '',
            status: 'configured', requirements: [], entity_ids: [], transports: [
              { kind: 'http', path: null, url_template: '/docs', command_template: null },
            ] }],
        },
      },
    }
    vi.mocked(useArtifacts).mockReturnValue([
      view as never,
      vi.fn(),
      { loading: false, error: null, runtimeOrigin: 'https://runtime.example:8443' },
    ])

    await act(async () => { root.render(<App />) })
    const adaptersTab = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
      .find((tab) => tab.textContent === 'Adapters')
    await act(async () => { adaptersTab!.click() })

    expect(container.querySelector<HTMLAnchorElement>('a[href="https://runtime.example:8443/docs"]')?.textContent).toBe('/docs')
  })

  it('retains selected output on refresh and falls back when that output is removed', async () => {
    const { useArtifacts } = await import('../src/useArtifacts')
    const entity = (output: string, name: string) => ({
      id: `${output}:${name}`, surface_id: `${output}:server`, route_id: null,
      kind: 'mcp.prompt', origin: 'native-local', name, title: name, description: '',
      enabled: true, requirements: [], input_schema: null, output_schema: null,
      schema_source: 'none', native_contract: { name }, examples: [],
    })
    const alphaEntity = entity('alpha', 'Alpha entity')
    const firstZetaEntity = entity('zeta', 'First entity')
    const secondZetaEntity = entity('zeta', 'Second entity')
    const makeDocument = (output: string, title: string, entities: Array<typeof alphaEntity>) => ({
      version: 1, output_name: output, adapter_name: 'adapter', title, description: '',
      status: 'configured', catalog_scope: 'managed', packages: [], requirements: [],
      surfaces: [{ id: `${output}:server`, name: 'server', interface: 'mcp', description: '',
        status: 'configured', transports: [], requirements: [], entity_ids: entities.map((item) => item.id) }],
      entities,
    })
    const alpha = makeDocument('alpha', 'Alpha', [alphaEntity])
    const zeta = makeDocument('zeta', 'Zeta', [firstZetaEntity, secondZetaEntity])
    const initial = { ...getDemoArtifact('exhaustive'), adapter_documents: { alpha, zeta } }
    vi.mocked(useArtifacts).mockReturnValue([initial as never, vi.fn(), null])
    await act(async () => { root.render(<App />) })
    const selectedDocumentTitle = () => Array.from(container.querySelectorAll('h2'))
      .map((heading) => heading.textContent)
      .find((title) => title === 'Alpha' || title === 'Zeta')
    const tab = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find((item) => item.textContent === 'Adapters')
    await act(async () => { tab!.click() })
    const chooseOutput = (name: string) => Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent?.includes(name) && button.textContent?.includes('entities'))
    await act(async () => { chooseOutput('zeta')!.click() })
    expect(selectedDocumentTitle()).toBe('Zeta')
    const secondEntityButton = Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent?.includes('Second entity'))
    await act(async () => { secondEntityButton!.click() })
    expect(Array.from(container.querySelectorAll('h3')).some((heading) => heading.textContent === 'Second entity')).toBe(true)

    const refreshed = { ...initial, adapter_documents: { alpha, zeta: { ...zeta, description: 'Updated document.' } } }
    vi.mocked(useArtifacts).mockReturnValue([refreshed as never, vi.fn(), null])
    await act(async () => { root.render(<App />) })
    expect(selectedDocumentTitle()).toBe('Zeta')
    expect(Array.from(container.querySelectorAll('h3')).some((heading) => heading.textContent === 'Second entity')).toBe(true)

    const zetaWithoutSelectedEntity = makeDocument('zeta', 'Zeta', [firstZetaEntity])
    const entityRemoved = { ...initial, adapter_documents: { alpha, zeta: zetaWithoutSelectedEntity } }
    vi.mocked(useArtifacts).mockReturnValue([entityRemoved as never, vi.fn(), null])
    await act(async () => { root.render(<App />) })
    expect(Array.from(container.querySelectorAll('h3')).some((heading) => heading.textContent === 'First entity')).toBe(true)

    const removed = { ...initial, adapter_documents: { alpha } }
    vi.mocked(useArtifacts).mockReturnValue([removed as never, vi.fn(), null])
    await act(async () => { root.render(<App />) })
    expect(selectedDocumentTitle()).toBe('Alpha')
  })

  it('resets adapter selection when user changes runtime source', async () => {
    const { useProjects } = await import('../src/useProjects')
    const { useArtifacts } = await import('../src/useArtifacts')
    vi.mocked(useProjects).mockReturnValue({
      projects: [
        { source: 'live', instance_id: 'runtime-a', project_key: 'project-a', app_name: 'app-a', display_name: 'Runtime A', last_seen_at: new Date().toISOString() },
        { source: 'live', instance_id: 'runtime-b', project_key: 'project-b', app_name: 'app-b', display_name: 'Runtime B', last_seen_at: new Date().toISOString() },
      ], loading: false,
    })
    const alpha = { version: 1, output_name: 'alpha', adapter_name: 'adapter', title: 'Alpha', description: '', status: 'configured', catalog_scope: 'managed', packages: [], requirements: [], surfaces: [], entities: [] }
    const zeta = { ...alpha, output_name: 'zeta', title: 'Zeta' }
    const view = { ...getDemoArtifact('exhaustive'), adapter_documents: { alpha, zeta } }
    vi.mocked(useArtifacts).mockReturnValue([view as never, vi.fn(), null])
    await act(async () => { root.render(<App />) })

    const selectTab = (label: string) => Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find((tab) => tab.textContent === label)
    const selectedDocumentTitle = () => Array.from(container.querySelectorAll('h2'))
      .map((heading) => heading.textContent)
      .find((title) => title === 'Alpha' || title === 'Zeta')
    await act(async () => { selectTab('Adapters')!.click() })
    const chooseOutput = (name: string) => Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent?.includes(name) && button.textContent?.includes('entities'))
    await act(async () => { chooseOutput('zeta')!.click() })
    expect(selectedDocumentTitle()).toBe('Zeta')

    await act(async () => { container.querySelector<HTMLButtonElement>('[data-testid="source-picker-button"]')!.click() })
    const runtimeB = Array.from(document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')).find((item) => item.textContent?.includes('Runtime B'))
    expect(runtimeB).toBeTruthy()
    await act(async () => { runtimeB!.click() })
    await act(async () => { selectTab('Adapters')!.click() })
    expect(selectedDocumentTitle()).toBe('Alpha')
  })
})
