import { afterEach, describe, expect, it, vi } from 'vitest'
import { webmcp } from '../src/plugin.js'
import { validateWebMCPArtifact } from '../src/artifacts.js'
import type { StackemicClientArtifacts } from '@lunisticai/stackemic/browser'

type TestArtifacts = StackemicClientArtifacts & {
  client_surfaces: {
    webmcp: {
      version: 1
      surfaces: Record<string, { tools: Array<{ endpoint_id: string; name: string; title: string | null; description: string }> }>
    }
  }
}

function artifacts(extra: Record<string, unknown> = {}): TestArtifacts {
  return {
    version: 3,
    generated_at: '2026-08-27T00:00:00Z',
    application: { id: 'app', root: '/tmp/app' },
    applications: {}, base_url: '/api',
    endpoints: {
      'Users.create': {
        id: 'Users.create', method: 'POST', path: '/users/{user_id}', summary: null,
        description: 'Create user', tags: [], path_params: ['user_id'], query_params: ['verbose'],
        query_param_schemas: { verbose: { type: 'boolean' } }, required_query_params: ['verbose'], request_required: true,
        request_schema: { type: 'object', properties: { name: { type: 'string', minLength: 1 } }, required: ['name'] },
        response_schema: { type: 'object' }, response_transport: 'json', stream_item_schema: null,
        success_status: '200', options: {}, error_contract: {}, related_methods: [],
      },
    },
    stacks: { 'app:Users': { export_name: 'Users', model_name: 'Users', module: 'app', primary_model_id: 'app:Users', model_ids: ['app:Users'], constellation_ids: [], surface_ids: ['app:public'], endpoint_ids: ['Users.create'], methods: { create: { endpoint_id: 'Users.create', http_method: 'POST', path: '/users/{user_id}', path_params: ['user_id'], query_params: ['verbose'], has_body: true } } } },
    exports: { Users: 'app:Users' }, models: { 'app:Users': { module: 'app', name: 'Users' } }, schemas: {},
    client_surfaces: { webmcp: { version: 1, surfaces: { public: { tools: [{ endpoint_id: 'Users.create', name: 'create_user', title: 'Create', description: 'Create user' }] } } } },
    ...extra,
  } as TestArtifacts
}

afterEach(() => {
  delete (globalThis as Record<string, unknown>).document
})

describe('WebMCP client plugin', () => {
  it('does not access document during SSR and reports unsupported', async () => {
    const result = webmcp({ surface: 'public' }).create({ artifacts: artifacts(), client: {} as never })!.webmcp
    expect(result.supported).toBe(false)
    await expect(result.ready).resolves.toBeUndefined()
  })

  it('registers selected tools with flat schema and maps request input', async () => {
    const registerTool = vi.fn().mockResolvedValue(undefined)
    Object.assign(globalThis, { document: { modelContext: { registerTool } } })
    const request = vi.fn().mockResolvedValue({ ok: true })
    const controller = webmcp({ surface: 'public', exposedTo: ['model'] }).create({ artifacts: artifacts(), client: { request } as never })!.webmcp
    await controller.ready
    expect(registerTool).toHaveBeenCalledWith(expect.objectContaining({ name: 'create_user', inputSchema: expect.objectContaining({ required: ['user_id', 'name', 'verbose'], properties: expect.objectContaining({ verbose: { type: 'boolean' } }) }) }), expect.objectContaining({ exposedTo: ['model'], signal: expect.any(AbortSignal) }))
    const tool = registerTool.mock.calls[0][0]
    await tool.execute({ user_id: 'u1', verbose: true, name: 'Ada' }, { signal: new AbortController().signal })
    expect(request).toHaveBeenCalledWith('Users.create', expect.objectContaining({ pathParams: { user_id: 'u1' }, query: { verbose: true }, body: { name: 'Ada' }, signal: expect.any(AbortSignal) }))
    controller.dispose(); controller.dispose()
    expect(registerTool.mock.calls[0][1].signal.aborted).toBe(true)
  })

  it('supports Chrome origin-trial execution without a context argument', async () => {
    const registerTool = vi.fn().mockResolvedValue(undefined)
    Object.assign(globalThis, { document: { modelContext: { registerTool } } })
    const request = vi.fn().mockResolvedValue({ ok: true })
    const controller = webmcp({ surface: 'public' }).create({
      artifacts: artifacts(),
      client: { request } as never,
    })!.webmcp
    await controller.ready

    const tool = registerTool.mock.calls[0][0]
    const result = await tool.execute({ user_id: 'u1', verbose: true, name: 'Ada' })

    expect(request).toHaveBeenCalledWith('Users.create', expect.objectContaining({
      pathParams: { user_id: 'u1' },
      query: { verbose: true },
      body: { name: 'Ada' },
    }))
    expect(result).toEqual({ ok: true })
  })

  it('keeps tool names independent across named surfaces', () => {
    const payload = artifacts()
    const webmcp = payload.client_surfaces.webmcp
    webmcp.surfaces.admin = {
      tools: [{ ...webmcp.surfaces.public.tools[0] }],
    }

    expect(() => validateWebMCPArtifact(payload, 'public')).not.toThrow()
  })

  it('selects one named surface', async () => {
    const payload = artifacts()
    payload.client_surfaces.webmcp.surfaces.admin = {
      tools: [
        { endpoint_id: 'Users.create', name: 'admin.create_user', title: null, description: 'Create user' },
      ],
    }
    const registerTool = vi.fn().mockResolvedValue(undefined)
    Object.assign(globalThis, { document: { modelContext: { registerTool } } })

    const controller = webmcp({ surface: 'admin' }).create({
      artifacts: payload,
      client: { request: vi.fn() } as never,
    })!.webmcp
    await controller.ready

    expect(controller.toolNames).toEqual(['admin.create_user'])
    expect(registerTool).toHaveBeenCalledTimes(1)
    expect(registerTool.mock.calls[0][0].name).toBe('admin.create_user')
  })

  it('rejects an absent configured surface before registration', () => {
    expect(() => webmcp({ surface: 'missing' }).create({
      artifacts: artifacts(),
      client: { request: vi.fn() } as never,
    })).toThrow(/not present/)
  })

  it('unregisters successful tools when one registration fails', async () => {
    const registerTool = vi.fn()
      .mockReturnValueOnce(undefined)
      .mockImplementationOnce(() => { throw new Error('registration failed') })
    Object.assign(globalThis, { document: { modelContext: { registerTool } } })
    const payload = artifacts()
    payload.client_surfaces.webmcp.surfaces.public.tools.push({
      endpoint_id: 'Users.create',
      name: 'create_user_alias',
      title: null,
      description: 'Create user alias',
    })

    const controller = webmcp({ surface: 'public' }).create({
      artifacts: payload,
      client: { request: vi.fn() } as never,
    })!.webmcp

    await expect(controller.ready).rejects.toThrow('registration failed')
    expect(registerTool.mock.calls[0][1].signal.aborted).toBe(true)
  })

  it('validates WebMCP artifact surfaces', () => {
    const payload = artifacts({
      client_surfaces: {
        webmcp: {
          version: 1,
          surfaces: {
            public: {
              tools: [{ endpoint_id: 'missing', name: 'bad name', title: null, description: '' }],
            },
          },
        },
      },
    })
    expect(() => validateWebMCPArtifact(payload, 'public')).toThrow()
  })

  it.each([
    {},
    { webmcp: { version: 1, surfaces: {} } },
    { webmcp: { version: 1, surfaces: { '': { tools: [] } } } },
  ])('rejects malformed client surface containers', (client_surfaces) => {
    expect(() => validateWebMCPArtifact(artifacts({ client_surfaces }), 'default')).toThrow()
  })

  it.each([
    { response_transport: 'sse', stream_item_schema: { type: 'object' }, options: { stream: true } },
    { response_transport: 'binary' },
    { success_status: '204' },
  ])('rejects tools that target ineligible endpoints', (endpointOverride) => {
    const payload = artifacts()
    Object.assign(payload.endpoints['Users.create'], endpointOverride)
    expect(() => validateWebMCPArtifact(payload, 'public')).toThrow(/ineligible endpoint/)
  })
})
