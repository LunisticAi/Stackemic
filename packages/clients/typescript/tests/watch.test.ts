import { afterEach, describe, expect, it, vi } from 'vitest'

import { watchStackemicClient } from '../src/watch.js'
import { makeStrictArtifact } from './helpers/strict-fixture.js'

vi.mock('../src/sync.js', () => ({
  sync: vi.fn(async () => undefined),
}))

function makeArtifacts(pathValue: string) {
  return makeStrictArtifact({
    endpoints: {
      'Ping.ping': {
        id: 'Ping.ping',
        method: 'GET',
        path: pathValue,
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        success_status: '200',
        options: {},
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {},
    exports: {},
    models: {},
    schemas: {},
  })
}

describe('watchStackemicClient URL polling', () => {
  const originalFetch = global.fetch

  afterEach(async () => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    global.fetch = originalFetch
  })

  it('reuses ETag headers and keeps a single-flight timeout polling loop', async () => {
    vi.useFakeTimers()
    const artifactUrl = 'http://127.0.0.1:8000/_stackemic/artifacts'
    const fetchCalls: RequestInit[] = []
    const payload = makeArtifacts('/ping')

    global.fetch = vi.fn(async (_url: string | URL, init?: RequestInit) => {
      fetchCalls.push(init ?? {})
      if (fetchCalls.length === 1) {
        return new Response(JSON.stringify(payload), {
          status: 200,
          headers: {
            'content-type': 'application/json',
            etag: '"v1"',
          },
        }) as Response
      }
      return new Response(null, {
        status: 304,
        headers: { etag: '"v1"' },
      }) as Response
    }) as typeof fetch

    const watcher = watchStackemicClient({ artifactUrl, outDir: '/tmp/stackemic-watch-test' })

    await vi.advanceTimersByTimeAsync(2200)
    expect(fetchCalls.length).toBeGreaterThanOrEqual(2)
    const secondHeaders = new Headers(fetchCalls[1]?.headers as HeadersInit)
    expect(secondHeaders.get('If-None-Match')).toBe('"v1"')

    await watcher.close()
  })
})
