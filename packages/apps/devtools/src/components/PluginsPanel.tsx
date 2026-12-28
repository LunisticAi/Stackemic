import { useMemo, useState } from 'react'
import { ToggleButton } from 'react-aria-components'

import type { DevtoolsPluginStateStatus, DevtoolsViewV5 } from '../devtoolsView'
import { countPluginWarnings, groupPluginStates } from '../pluginStates'

function statusClass(status: DevtoolsPluginStateStatus): string {
  if (status === 'failed') return 'border-danger/30 bg-danger-bg text-danger'
  if (status === 'configuration-required') return 'border-warning/30 bg-warning-bg text-warning'
  if (status === 'disabled') return 'border-line bg-surface-muted text-muted'
  return 'border-success/30 bg-success-bg text-success'
}

export function PluginsPanel(props: { artifacts: DevtoolsViewV5 }) {
  const [hideReady, setHideReady] = useState(false)
  const states = props.artifacts.plugin_states
  const diagnostics = props.artifacts.plugin_diagnostics
  const groups = useMemo(() => groupPluginStates(states, { hideReady }), [states, hideReady])
  const warningCount = countPluginWarnings(states)
  const hiddenReadyCount = hideReady ? states.filter((state) => state.status === 'ready').length : 0

  if (!states.length && !diagnostics.length) {
    return <div className="panel-card text-sm text-muted">No plugin states for this source.</div>
  }

  return (
    <div className="space-y-4">
      <section className="panel-card">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="panel-heading">Plugin runtime</div>
            <h2 className="mt-1 panel-title">Availability and warnings</h2>
          </div>
          <div data-testid="plugin-summary" className="flex flex-wrap items-center gap-2">
            <span className="stat-chip">{states.length} states</span>
            <span className={`stat-chip ${warningCount ? 'border-warning/30 text-warning' : ''}`}>
              {warningCount} warnings
            </span>
            <ToggleButton
              data-testid="plugin-hide-ready"
              isSelected={hideReady}
              onChange={setHideReady}
              className={({ isSelected, isFocusVisible }) =>
                `stat-chip cursor-pointer transition ${isSelected ? 'border-primary bg-primary text-on-primary' : 'hover:border-primary/50'} ${
                  isFocusVisible ? 'outline-none ring-2 ring-focus' : ''
                }`
              }
            >
              Hide ready
            </ToggleButton>
          </div>
        </div>
        {hiddenReadyCount ? (
          <div className="mt-3 text-xs text-muted">{hiddenReadyCount} ready states hidden</div>
        ) : null}
      </section>

      {diagnostics.length ? (
        <section className="panel-card space-y-2">
          <div className="panel-heading text-warning">Warnings</div>
          {diagnostics.map((diagnostic, index) => (
            <div key={`${diagnostic.code}:${diagnostic.plugin}:${diagnostic.scope}:${index}`} className="rounded-xl border border-warning/30 bg-warning-bg px-3 py-2.5 text-sm">
              <div className="font-semibold text-warning">{diagnostic.plugin} · {diagnostic.status}</div>
              <div className="mt-1 font-mono text-[11px] text-muted">{diagnostic.code}</div>
              <div className="mt-1 text-xs leading-5 text-content">{diagnostic.reason}</div>
              {diagnostic.locations.length ? (
                <div className="mt-1 text-xs leading-5 text-muted">Locations: {diagnostic.locations.join(', ')}</div>
              ) : null}
              <div className="mt-1 text-xs leading-5 text-muted">{diagnostic.behavior}</div>
              <div className="mt-1 text-xs leading-5 text-content">Remedy: {diagnostic.remedy}</div>
            </div>
          ))}
        </section>
      ) : null}

      {groups.map((group) => (
        <section key={group.key} data-testid="plugin-scope-group" className="panel-card">
          <div className="flex items-center justify-between gap-3">
            <h3 className="text-sm font-semibold text-content">{group.label}</h3>
            <span className="soft-pill">{group.states.length}</span>
          </div>
          <div className="mt-3 grid gap-2 xl:grid-cols-2">
            {group.states.map((state, index) => (
              <div key={`${state.identity}:${index}`} className="rounded-xl border border-line bg-surface-muted px-3 py-2.5">
                <div className="flex items-center justify-between gap-3">
                  <span className="truncate text-sm font-semibold text-content">{state.identity}</span>
                  <span className={`soft-pill ${statusClass(state.status)}`}>{state.status}</span>
                </div>
                {state.distribution ? <div className="mt-1 text-xs text-muted">{state.distribution}</div> : null}
                {state.reason ? <div className="mt-1 text-xs leading-5 text-muted">{state.reason}</div> : null}
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}
