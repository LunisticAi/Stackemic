import type { DevtoolsAdapterExposure } from '../devtoolsView'

type EndpointTransportBadgesProps = {
  method: string
  adapterExposure?: Record<string, DevtoolsAdapterExposure[]>
  stream?: boolean
  size?: 'compact' | 'regular'
  tone?: 'surface' | 'hero'
}

export function endpointMethodTone(method: string): string {
  switch (method) {
    case 'GET':
      return 'bg-success-bg text-success ring-success/25'
    case 'POST':
      return 'bg-info-bg text-info ring-info/25'
    case 'PATCH':
      return 'bg-warning-bg text-warning ring-warning/25'
    case 'PUT':
      return 'bg-tertiary/12 text-tertiary ring-tertiary/25'
    case 'DELETE':
      return 'bg-danger-bg text-danger ring-danger/25'
    default:
      return 'bg-line/60 text-muted ring-line'
  }
}

function exposureLabel(exposure: DevtoolsAdapterExposure): string {
  if (exposure.output_name === 'fastmcp' && exposure.visible === false) {
    return 'MCP off'
  }
  if (exposure.transport === 'http') {
    return 'HTTP'
  }
  if (exposure.transport === 'websocket') {
    return 'WS'
  }
  if (exposure.transport === 'server') {
    return 'Server'
  }
  if (exposure.transport === 'mcp') {
    if (exposure.kind === 'resource' || exposure.kind === 'resource_template') return 'MCP resource'
    if (exposure.kind === 'prompt') return 'MCP prompt'
    return 'MCP tool'
  }
  return String(exposure.transport).toUpperCase()
}

function exposureTone(exposure: DevtoolsAdapterExposure): string {
  if (exposure.output_name === 'fastmcp' && exposure.visible === false) {
    return 'border-line bg-surface-muted text-muted'
  }
  if (exposure.transport === 'mcp') {
    return 'border-secondary/30 bg-secondary/12 text-secondary'
  }
  if (exposure.transport === 'websocket') {
    return 'border-info/30 bg-info-bg text-info'
  }
  if (exposure.transport === 'server') {
    return 'border-line bg-surface-muted text-muted dark:border-line dark:bg-surface dark:text-content'
  }
  return 'border-primary/30 bg-primary/12 text-primary'
}

export function EndpointTransportBadges({
  method,
  adapterExposure,
  stream = false,
  size = 'compact',
}: EndpointTransportBadgesProps) {
  const methodClassName = size === 'regular' ? 'px-3 py-1 text-[11px]' : 'px-2 py-0.5 text-[10px]'
  const exposureClassName = size === 'regular' ? 'px-3 py-1 text-[11px]' : 'px-2 py-0.5 text-[10px]'
  const allExposures = Object.entries(adapterExposure || {})
    .sort(([left], [right]) => left.localeCompare(right))
    .flatMap(([, exposures]) => exposures)
  const exposures = [...new Map([...allExposures]
    .sort((left, right) => left.output_name.localeCompare(right.output_name)
      || left.surface_name.localeCompare(right.surface_name)
      || String(left.kind).localeCompare(String(right.kind)))
    .map((exposure) => [`${exposure.output_name}:${exposureLabel(exposure)}`, exposure] as const)).values()]

  return (
    <>
      {stream ? (
        <span className={`inline-flex shrink-0 items-center rounded-pill border border-info/30 bg-info-bg font-semibold text-info ring-1 ${exposureClassName}`}>
          SSE
        </span>
      ) : null}
      {exposures.map((exposure) => (
        <span
          key={`${exposure.output_name}:${exposureLabel(exposure)}`}
          title={`${exposure.output_name} · ${exposure.surface_name} · ${exposure.adapter_name}`}
          className={`inline-flex shrink-0 items-center rounded-pill font-semibold ring-1 ${exposureClassName} ${exposureTone(exposure)}`}
        >
          {exposureLabel(exposure)}
        </span>
      ))}
      <span className={`inline-flex shrink-0 items-center rounded-pill font-semibold uppercase ring-1 ${methodClassName} ${endpointMethodTone(method)}`}>
        {method}
      </span>
    </>
  )
}
