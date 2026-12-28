import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { createRoot, type Root } from 'react-dom/client'
import { act } from 'react'

import { PluginsPanel } from '../src/components/PluginsPanel'
import type { DevtoolsPluginState, DevtoolsPluginStateStatus } from '../src/devtoolsView'
import { getDemoArtifact } from '../src/mockArtifacts'
import { countPluginWarnings, groupPluginStates } from '../src/pluginStates'

function state(
  identity: string,
  status: DevtoolsPluginStateStatus,
  scope: { kind: 'app' | 'stack'; name: string },
): DevtoolsPluginState {
  return {
    identity,
    scope: { kind: scope.kind, id: `${scope.kind}:${scope.name}`, name: scope.name, stack_name: null },
    status,
    source: 'installed',
    distribution: `stackemic-${identity}`,
    entry_point: null,
    reason: `${identity} is ${status}`,
    plugin: null,
  }
}

const STATES = [
  state('ratelimit', 'ready', { kind: 'stack', name: 'UserStack' }),
  state('auth', 'ready', { kind: 'stack', name: 'UserStack' }),
  state('cache', 'failed', { kind: 'stack', name: 'UserStack' }),
  state('audit', 'disabled', { kind: 'stack', name: 'ArticleStack' }),
  state('auth', 'configuration-required', { kind: 'app', name: 'app' }),
  state('logging', 'ready', { kind: 'app', name: 'app' }),
]

describe('plugin state grouping', () => {
  it('groups by scope with the application first and problems first in each group', () => {
    const groups = groupPluginStates(STATES, { hideReady: false })

    expect(groups.map((group) => group.label)).toEqual(['app: app', 'stack: ArticleStack', 'stack: UserStack'])
    expect(groups[0].states.map((item) => item.identity)).toEqual(['auth', 'logging'])
    expect(groups[2].states.map((item) => `${item.identity}:${item.status}`)).toEqual([
      'cache:failed',
      'auth:ready',
      'ratelimit:ready',
    ])
  })

  it('hides ready states and drops groups that become empty', () => {
    const groups = groupPluginStates(
      [...STATES, state('events', 'ready', { kind: 'stack', name: 'OnlyReadyStack' })],
      { hideReady: true },
    )

    expect(groups.map((group) => group.label)).toEqual(['app: app', 'stack: ArticleStack', 'stack: UserStack'])
    expect(groups.flatMap((group) => group.states).some((item) => item.status === 'ready')).toBe(false)
  })

  it('counts failed and configuration-required states as warnings', () => {
    expect(countPluginWarnings(STATES)).toBe(2)
    expect(countPluginWarnings([state('auth', 'ready', { kind: 'app', name: 'app' })])).toBe(0)
  })
})

describe('PluginsPanel', () => {
  let container: HTMLDivElement
  let root: Root

  beforeEach(() => {
    ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)
  })

  afterEach(() => {
    act(() => root.unmount())
    container.remove()
  })

  function artifactWithPlugins() {
    const artifact = getDemoArtifact('exhaustive')
    artifact.plugin_states = STATES
    artifact.plugin_diagnostics = [
      {
        code: 'STACKEMIC_PLUGIN_INACTIVE',
        plugin: 'cache',
        scope: 'stack:Article',
        status: 'disabled',
        reason: 'disabled by application selection',
        locations: ['models:Article.list'],
        behavior: 'execution remains uncached',
        remedy: 'Pass an initialized Cache plugin object in plugins=[...].',
      },
    ]
    return artifact
  }

  it('renders grouped states, a summary, and actionable diagnostics', async () => {
    await act(async () => root.render(<PluginsPanel artifacts={artifactWithPlugins()} />))

    const groups = Array.from(container.querySelectorAll('[data-testid="plugin-scope-group"]'))
    expect(groups.map((group) => group.querySelector('h3')?.textContent)).toEqual([
      'app: app',
      'stack: ArticleStack',
      'stack: UserStack',
    ])
    expect(container.querySelector('[data-testid="plugin-summary"]')?.textContent).toContain('6 states')
    expect(container.querySelector('[data-testid="plugin-summary"]')?.textContent).toContain('2 warnings')
    expect(container.textContent).toContain('STACKEMIC_PLUGIN_INACTIVE')
    expect(container.textContent).toContain('Pass an initialized Cache plugin object')
  })

  it('hides ready states with the filter and says how many are hidden', async () => {
    await act(async () => root.render(<PluginsPanel artifacts={artifactWithPlugins()} />))
    expect(container.textContent).toContain('logging is ready')

    const filter = container.querySelector<HTMLElement>('[data-testid="plugin-hide-ready"]')
    expect(filter).toBeTruthy()
    await act(async () => filter!.click())

    expect(container.textContent).not.toContain('logging is ready')
    expect(container.textContent).toContain('cache is failed')
    expect(container.textContent).toContain('3 ready states hidden')
  })

  it('shows an empty state when the source has no plugin states', async () => {
    const artifact = getDemoArtifact('exhaustive')
    artifact.plugin_states = []
    artifact.plugin_diagnostics = []
    await act(async () => root.render(<PluginsPanel artifacts={artifact} />))

    expect(container.textContent).toContain('No plugin states for this source.')
  })
})
