import type {
  StackemicClientArtifacts,
  StackemicEndpointArtifactV3,
} from '@stackemic/typescript/browser'
import {
  selectedWebMCPSurface,
} from './artifacts.js'
import type {
  StackemicWebMCPToolArtifact,
} from './artifacts.js'

export interface StackemicWebMCPTool {
  name: string
  title?: string | null
  description: string
  inputSchema?: Record<string, unknown>
  execute: (input: Record<string, unknown>, context?: { signal: AbortSignal }) => Promise<unknown>
}

interface ModelContext {
  registerTool(
    tool: StackemicWebMCPTool,
    options?: { signal?: AbortSignal; exposedTo?: readonly string[] },
  ): void | Promise<void>
}

interface WebDocument { modelContext?: ModelContext }

export interface StackemicWebMCPController {
  readonly surface: string
  readonly supported: boolean
  readonly toolNames: readonly string[]
  readonly ready: Promise<void>
  dispose(): void
}

interface RequestClient { request(id: string, init: unknown): Promise<unknown> }

interface WebMCPPluginContext {
  artifacts: StackemicClientArtifacts
  client: unknown
}

function modelContext(): ModelContext | undefined {
  const candidate = (globalThis as unknown as { document?: WebDocument }).document?.modelContext
  return candidate && typeof candidate.registerTool === 'function' ? candidate : undefined
}

function objectSchema(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined
}

function inputSchema(endpoint: StackemicEndpointArtifactV3): Record<string, unknown> | undefined {
  const body = objectSchema(endpoint.request_schema)
  const bodyProperties = objectSchema(body?.properties) ?? {}
  const properties: Record<string, unknown> = { ...bodyProperties }
  const required = new Set<string>()
  for (const name of endpoint.path_params) {
    properties[name] = properties[name] ?? endpoint.path_param_schemas?.[name] ?? { type: 'string' }
    required.add(name)
  }
  for (const key of Array.isArray(body?.required) ? body.required : []) {
    if (typeof key === 'string') required.add(key)
  }
  for (const name of endpoint.query_params) {
    properties[name] = properties[name] ?? endpoint.query_param_schemas?.[name] ?? { type: 'string' }
  }
  for (const name of endpoint.required_query_params ?? []) required.add(name)
  if (!Object.keys(properties).length) return undefined
  const schema: Record<string, unknown> = { ...body, type: 'object', properties }
  if (required.size) schema.required = [...required]
  return schema
}

function requestInput(
  endpoint: StackemicEndpointArtifactV3,
  input: Record<string, unknown>,
  signal: AbortSignal,
): Record<string, unknown> {
  const pathParams: Record<string, unknown> = {}
  const query: Record<string, unknown> = {}
  const body: Record<string, unknown> = {}
  const paths = new Set(endpoint.path_params)
  const queries = new Set(endpoint.query_params)
  for (const [key, value] of Object.entries(input)) {
    if (paths.has(key)) pathParams[key] = value
    else if (queries.has(key)) query[key] = value
    else body[key] = value
  }
  const init: Record<string, unknown> = { signal }
  if (Object.keys(pathParams).length) init.pathParams = pathParams
  if (Object.keys(query).length) init.query = query
  if (endpoint.request_schema !== null && Object.keys(body).length) init.body = body
  return init
}

export function createWebMCPController(
  { artifacts, client }: WebMCPPluginContext,
  options: { surface?: string; exposedTo?: readonly string[] },
): StackemicWebMCPController {
  const surface = options.surface ?? 'default'
  const selected = selectedWebMCPSurface(artifacts, surface)
  const context = modelContext()
  const tools: readonly StackemicWebMCPToolArtifact[] = selected.tools
  const endpointMap = artifacts.endpoints
  const toolNames = tools.map((tool) => tool.name)
  const registration = new AbortController()
  const registrations: Promise<void>[] = []

  if (context) {
    for (const tool of tools) {
      const endpoint = endpointMap[tool.endpoint_id]
      const schema = inputSchema(endpoint)
      const registrationOptions = options.exposedTo === undefined
        ? { signal: registration.signal }
        : { signal: registration.signal, exposedTo: options.exposedTo }
      registrations.push(
        Promise.resolve().then(() => context.registerTool(
          {
            name: tool.name,
            title: tool.title,
            description: tool.description,
            ...(schema ? { inputSchema: schema } : {}),
            execute: async (input, executionContext) => (
              (client as unknown as RequestClient).request(
                tool.endpoint_id,
                requestInput(endpoint, input, executionContext?.signal ?? registration.signal),
              )
            ),
          },
          registrationOptions,
        )),
      )
    }
  }

  return {
    surface,
    supported: Boolean(context),
    toolNames,
    ready: Promise.all(registrations).then(
      () => undefined,
      (error: unknown) => {
        registration.abort()
        throw error
      },
    ),
    dispose: () => registration.abort(),
  }
}
