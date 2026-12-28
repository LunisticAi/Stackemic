import {
  assertStrictArtifactV3,
} from '@stackemic/typescript/browser'
import type {
  StackemicClientArtifacts,
  StackemicEndpointArtifactV3,
} from '@stackemic/typescript/browser'

const NAME_SAFE = /^[A-Za-z0-9_.-]{1,128}$/

export interface StackemicWebMCPToolArtifact {
  readonly endpoint_id: string
  readonly name: string
  readonly title: string | null
  readonly description: string
}

export interface StackemicWebMCPSurfaceArtifact {
  readonly tools: readonly StackemicWebMCPToolArtifact[]
}

export interface StackemicWebMCPArtifact {
  readonly version: 1
  readonly surfaces: Readonly<Record<string, StackemicWebMCPSurfaceArtifact>>
}

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function assertSurfaceName(value: unknown, label: string): asserts value is string {
  if (typeof value !== 'string' || value.trim() !== value || value.length === 0) {
    throw new Error(`Invalid WebMCP surface: ${label}`)
  }
}

function webmcpArtifact(artifacts: StackemicClientArtifacts): StackemicWebMCPArtifact {
  const surfaces = artifacts.client_surfaces as { webmcp?: unknown } | undefined
  const webmcp = surfaces?.webmcp
  if (!isObject(webmcp) || webmcp.version !== 1 || !isObject(webmcp.surfaces)) {
    throw new Error('Invalid client_surfaces.webmcp')
  }
  if (Object.keys(webmcp).some((key) => key !== 'version' && key !== 'surfaces')) {
    throw new Error('Invalid client_surfaces.webmcp')
  }
  if (Object.keys(webmcp.surfaces).length === 0) {
    throw new Error('Invalid client_surfaces.webmcp surfaces')
  }
  return webmcp as unknown as StackemicWebMCPArtifact
}

function validateTool(
  tool: unknown,
  surface: string,
  endpoints: Readonly<Record<string, StackemicEndpointArtifactV3>>,
  names: Set<string>,
): asserts tool is StackemicWebMCPToolArtifact {
  if (!isObject(tool) || Object.keys(tool).length !== 4 || Object.keys(tool).some(
    (key) => !['endpoint_id', 'name', 'title', 'description'].includes(key),
  )) {
    throw new Error(`Invalid WebMCP tool: ${surface}`)
  }
  if (typeof tool.endpoint_id !== 'string' || !tool.endpoint_id) {
    throw new Error('WebMCP tool missing endpoint_id')
  }
  if (!endpoints[tool.endpoint_id]) {
    throw new Error(`WebMCP tool references unknown endpoint: ${tool.endpoint_id}`)
  }
  if (typeof tool.name !== 'string' || !NAME_SAFE.test(tool.name)) {
    throw new Error(`Invalid WebMCP tool name: ${String(tool.name)}`)
  }
  if (names.has(tool.name)) throw new Error(`Duplicate WebMCP tool name: ${tool.name}`)
  names.add(tool.name)
  if (tool.title !== null && typeof tool.title !== 'string') {
    throw new Error(`Invalid WebMCP tool title: ${tool.name}`)
  }
  if (typeof tool.description !== 'string' || !tool.description) {
    throw new Error(`Invalid WebMCP tool description: ${tool.name}`)
  }
  const endpoint = endpoints[tool.endpoint_id]
  if (
    endpoint.response_transport === 'sse'
    || endpoint.response_transport === 'binary'
    || endpoint.success_status === '204'
  ) {
    throw new Error(`WebMCP tool references ineligible endpoint: ${tool.endpoint_id}`)
  }
}

export function validateWebMCPArtifact(
  artifacts: StackemicClientArtifacts,
  surface: string,
): StackemicWebMCPArtifact {
  assertStrictArtifactV3(artifacts)
  assertSurfaceName(surface, surface)
  const webmcp = webmcpArtifact(artifacts)
  if (!Object.prototype.hasOwnProperty.call(webmcp.surfaces, surface)) {
    throw new Error(`WebMCP surface is not present in artifacts: ${surface}`)
  }
  for (const [surfaceName, value] of Object.entries(webmcp.surfaces)) {
    assertSurfaceName(surfaceName, surfaceName)
    if (!isObject(value) || Object.keys(value).some((key) => key !== 'tools') || !Array.isArray(value.tools)) {
      throw new Error(`Invalid WebMCP surface: ${surfaceName}`)
    }
    const names = new Set<string>()
    for (const tool of value.tools) validateTool(tool, surfaceName, artifacts.endpoints, names)
  }
  return webmcp
}

export function selectedWebMCPSurface(
  artifacts: StackemicClientArtifacts,
  surface: string,
): StackemicWebMCPSurfaceArtifact {
  return validateWebMCPArtifact(artifacts, surface).surfaces[surface]
}
