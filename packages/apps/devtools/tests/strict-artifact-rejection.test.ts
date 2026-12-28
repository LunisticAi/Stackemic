import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { assertDevtoolsViewV5, validateDevtoolsView } from '../src/devtoolsView'
import { getDemoArtifact } from '../src/mockArtifacts'
import { useArtifacts } from '../src/useArtifacts'
import { childRecord, cloneAsMutableRecord } from './mutableRecord'

type HookValue = ReturnType<typeof useArtifacts>

function ArtifactsProbe(props: {
  sourceUrl: string
  liveArtifactsEtag?: string
  onValue: (value: HookValue) => void
}) {
  props.onValue(useArtifacts(props.sourceUrl, props.liveArtifactsEtag))
  return null
}

function mockResponse(status: number, payload?: unknown, headers: Record<string, string> = {}): Response {
  return {
    status,
    ok: status >= 200 && status < 300,
    statusText: status === 200 ? 'OK' : '',
    headers: new Headers(headers),
    json: async () => payload,
  } as Response
}

afterEach(() => vi.unstubAllGlobals())

describe('devtools view payload rejection', () => {
  it('rejects V5 payloads missing the full app graph', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive')) as Record<string, unknown>
    delete invalid.app_graph

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow('Missing or invalid app configuration graph.')
  })

  it('rejects route endpoint mappings to endpoints absent from the view', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    childRecord(invalid, 'route_endpoint_ids')['unreferenced-route'] = 'missing-endpoint'

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow('Invalid route_endpoint_ids entry: unreferenced-route')
  })

  it.each([null, [], 'graph', 42])('rejects malformed app_graph %j', (app_graph) => {
    const invalid = { ...getDemoArtifact('exhaustive'), app_graph }
    expect(() => assertDevtoolsViewV5(invalid)).toThrow('Missing or invalid app configuration graph.')
  })

  it('rejects pre-v5 DevTools payloads', () => {
    const payload = {
      version: 4,
      generated_at: new Date().toISOString(),
      source_artifacts_version: 3,
      endpoints: {},
      models: {},
      stacks: {},
    }

    expect(validateDevtoolsView(payload)).toBe(false)
    expect(() => assertDevtoolsViewV5(payload)).toThrow('Unsupported DevTools view version: 4')
  })

  it('rejects payloads derived from strict V2 artifacts', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    invalid.source_artifacts_version = 2

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow('Unsupported source_artifacts_version: 2')
  })

  it('rejects payloads missing stack ownership metadata', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    delete childRecord(childRecord(invalid, 'stacks'), 'demo_exhaustive:Billing').plugin_application_ids

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow(
      'Stack missing plugin_application_ids: demo_exhaustive:Billing',
    )
  })

  it('rejects payloads missing adapter documents', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    delete invalid.adapter_documents

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow('Missing adapter_documents')
  })

  it('rejects V5 payloads that still contain legacy card fields', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive')) as Record<string, unknown>
    invalid.adapter_docs = {}

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow('Legacy adapter documentation fields are not supported.')
  })

  it('rejects malformed plugin requirement entries', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    childRecord(childRecord(invalid, 'plugins'), 'app:app:fastmcp:default').requirements = [
      { kind: '', name: 'fastmcp', required: true, reason: 'x' },
    ]

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow(
      'Plugin application requirements[0].kind invalid: app:app:fastmcp:default',
    )
  })

  it('rejects malformed endpoint snippets', () => {
    const invalid = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    childRecord(childRecord(invalid, 'endpoints'), 'Billing.create_invoice').snippets = {
      javascript: 1,
      python: 'ok',
    }

    expect(validateDevtoolsView(invalid)).toBe(false)
    expect(() => assertDevtoolsViewV5(invalid)).toThrow(
      'Endpoint snippets invalid: Billing.create_invoice',
    )
  })
})

describe('runtime origin watch state', () => {
  it('commits only valid origin after V5 validation, preserves last good state on failure, and resets on source change', async () => {
    const validPayload = structuredClone(getDemoArtifact('exhaustive'))
    const invalidOriginPayload = structuredClone(getDemoArtifact('exhaustive'))
    const invalidDocument = cloneAsMutableRecord(getDemoArtifact('exhaustive'))
    delete invalidDocument.app_graph
    let finishChangedSource: ((response: Response) => void) | null = null
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(mockResponse(200, validPayload, {
        etag: '"one"',
        'x-stackemic-runtime-origin': 'https://runtime.example:8443',
      }))
      .mockResolvedValueOnce(mockResponse(200, invalidOriginPayload, {
        etag: '"two"',
        'x-stackemic-runtime-origin': 'https://user:pass@runtime.example/path',
      }))
      .mockResolvedValueOnce(mockResponse(200, invalidOriginPayload, {
        etag: '"two"',
        'x-stackemic-runtime-origin': 'https://user:pass@runtime.example/path',
      }))
      .mockResolvedValueOnce(mockResponse(200, invalidDocument, {
        etag: '"three"',
        'x-stackemic-runtime-origin': 'https://other.example',
      }))
      .mockImplementationOnce(() => new Promise<Response>((resolve) => { finishChangedSource = resolve }))
    vi.stubGlobal('fetch', fetchMock)

    const state: { value: HookValue | null } = { value: null }
    const container = document.createElement('div')
    const root = createRoot(container)
    const render = async (sourceUrl: string, liveArtifactsEtag?: string) => act(async () => {
      root.render(createElement(ArtifactsProbe, { sourceUrl, liveArtifactsEtag, onValue: (next) => { state.value = next } }))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    try {
      await render('/stackemic/view?instance_id=one')
      expect(state.value?.[2]?.runtimeOrigin).toBe('https://runtime.example:8443')
      const lastGoodArtifacts = state.value?.[0]
      expect(lastGoodArtifacts).toBeTruthy()

      await render('/stackemic/view?instance_id=one', 'refresh')
      expect(state.value?.[2]?.error).toBe('Invalid runtime origin response header.')
      expect(state.value?.[2]?.runtimeOrigin).toBe('https://runtime.example:8443')
      expect(state.value?.[0]).toBe(lastGoodArtifacts)

      await render('/stackemic/view?instance_id=one', 'repeated-refresh')
      expect(state.value?.[2]?.error).toBe('Invalid runtime origin response header.')
      expect(state.value?.[2]?.loading).toBe(false)
      expect(state.value?.[2]?.runtimeOrigin).toBe('https://runtime.example:8443')
      expect(state.value?.[0]).toBe(lastGoodArtifacts)

      await render('/stackemic/view?instance_id=one', 'second-refresh')
      expect(state.value?.[2]?.error).toBe('Missing or invalid app configuration graph.')
      expect(state.value?.[2]?.runtimeOrigin).toBe('https://runtime.example:8443')
      expect(state.value?.[0]).toBe(lastGoodArtifacts)

      await render('/stackemic/view?instance_id=two')
      expect(state.value?.[0]).toBeNull()
      expect(state.value?.[2]?.runtimeOrigin).toBeNull()
      expect(state.value?.[2]?.loading).toBe(true)
    } finally {
      await act(async () => root.unmount())
    }
    expect(finishChangedSource).toBeTruthy()
  })

  it('304 validates changed origin, preserves origin when absent, and preserves artifacts', async () => {
    const payload = structuredClone(getDemoArtifact('exhaustive'))
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(mockResponse(200, payload, {
        etag: '"one"',
        'x-stackemic-runtime-origin': 'http://runtime.example:8080',
      }))
      .mockResolvedValueOnce(mockResponse(304, undefined, {
        etag: '"one"',
        'x-stackemic-runtime-origin': 'https://user:pass@other.example',
      }))
      .mockResolvedValueOnce(mockResponse(304, undefined, { etag: '"one"' }))
      .mockResolvedValueOnce(mockResponse(304, undefined, {
        etag: '"one"',
        'x-stackemic-runtime-origin': 'https://other.example:8443',
      }))
    vi.stubGlobal('fetch', fetchMock)

    const state: { value: HookValue | null } = { value: null }
    const container = document.createElement('div')
    const root = createRoot(container)
    const render = async (liveArtifactsEtag?: string) => act(async () => {
      root.render(createElement(ArtifactsProbe, {
        sourceUrl: '/stackemic/view?instance_id=one', liveArtifactsEtag, onValue: (next) => { state.value = next },
      }))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    try {
      await render()
      const lastGoodArtifacts = state.value?.[0]
      expect(lastGoodArtifacts).toBeTruthy()
      await render('refresh')
      expect(state.value?.[2]?.error).toBe('Invalid runtime origin response header.')
      expect(state.value?.[2]?.loading).toBe(false)
      expect(state.value?.[2]?.runtimeOrigin).toBe('http://runtime.example:8080')
      expect(state.value?.[0]).toBe(lastGoodArtifacts)

      await render('missing-origin')
      expect(state.value?.[2]?.error).toBeNull()
      expect(state.value?.[2]?.loading).toBe(false)
      expect(state.value?.[2]?.runtimeOrigin).toBe('http://runtime.example:8080')
      expect(state.value?.[0]).toBe(lastGoodArtifacts)

      await render('changed-origin')
      expect(state.value?.[2]?.error).toBeNull()
      expect(state.value?.[2]?.loading).toBe(false)
      expect(state.value?.[2]?.runtimeOrigin).toBe('https://other.example:8443')
      expect(state.value?.[0]).toBe(lastGoodArtifacts)
    } finally {
      await act(async () => root.unmount())
    }
  })
})
