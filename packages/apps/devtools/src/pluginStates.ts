import type { DevtoolsPluginState, DevtoolsPluginStateStatus } from './devtoolsView'

const STATUS_ORDER: DevtoolsPluginStateStatus[] = [
  'failed',
  'configuration-required',
  'disabled',
  'ready',
  'selected',
  'installed',
]

const WARNING_STATUSES = new Set<DevtoolsPluginStateStatus>(['failed', 'configuration-required'])

export type PluginScopeGroup = {
  key: string
  label: string
  states: DevtoolsPluginState[]
}

export function isPluginWarning(state: DevtoolsPluginState): boolean {
  return WARNING_STATUSES.has(state.status)
}

export function countPluginWarnings(states: DevtoolsPluginState[]): number {
  return states.filter(isPluginWarning).length
}

function compareStates(left: DevtoolsPluginState, right: DevtoolsPluginState): number {
  return STATUS_ORDER.indexOf(left.status) - STATUS_ORDER.indexOf(right.status)
    || left.identity.localeCompare(right.identity)
}

/** Group plugin states per scope: the application first, then stacks by name; problems first. */
export function groupPluginStates(
  states: DevtoolsPluginState[],
  options: { hideReady: boolean },
): PluginScopeGroup[] {
  const groups = new Map<string, PluginScopeGroup & { kind: string; name: string }>()
  for (const state of states) {
    if (options.hideReady && state.status === 'ready') continue
    const key = `${state.scope.kind}:${state.scope.id}`
    const group = groups.get(key) ?? {
      key,
      kind: state.scope.kind,
      name: state.scope.name,
      label: `${state.scope.kind}: ${state.scope.name}`,
      states: [],
    }
    group.states.push(state)
    groups.set(key, group)
  }
  return [...groups.values()]
    .sort((left, right) =>
      Number(left.kind !== 'app') - Number(right.kind !== 'app') || left.name.localeCompare(right.name))
    .map(({ key, label, states: groupStates }) => ({ key, label, states: groupStates.sort(compareStates) }))
}
