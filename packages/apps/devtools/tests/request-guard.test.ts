import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import fs from 'node:fs/promises'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'

import { isAllowedRequest } from '../requestGuard'
import { createDevtoolsServer } from '../src/server/server'

describe('isAllowedRequest', () => {
  it.each([
    ['localhost:5174'],
    ['localhost'],
    ['127.0.0.1:5174'],
    ['127.0.0.1'],
    ['[::1]:5174'],
    ['[::1]'],
  ])('accepts the loopback Host %s', (host) => {
    expect(isAllowedRequest({ host })).toBe(true)
  })

  it.each([
    ['evil.example:5174'],
    ['attacker.test'],
    ['127.0.0.1.nip.io:5174'],
    ['192.168.1.20:5174'],
    ['0.0.0.0:5174'],
  ])('refuses the foreign Host %s', (host) => {
    expect(isAllowedRequest({ host })).toBe(false)
  })

  it('refuses a request without a Host header', () => {
    expect(isAllowedRequest({})).toBe(false)
  })

  it('accepts an Origin whose host is the same as the Host header', () => {
    expect(isAllowedRequest({ host: 'localhost:5174', origin: 'http://localhost:5174' })).toBe(true)
    expect(isAllowedRequest({ host: '[::1]:5174', origin: 'http://[::1]:5174' })).toBe(true)
  })

  it('refuses a foreign Origin on a loopback Host', () => {
    expect(isAllowedRequest({ host: 'localhost:5174', origin: 'http://evil.example' })).toBe(false)
    expect(isAllowedRequest({ host: '127.0.0.1:5174', origin: 'http://localhost:5174' })).toBe(false)
  })

  it('refuses an opaque Origin', () => {
    expect(isAllowedRequest({ host: 'localhost:5174', origin: 'null' })).toBe(false)
  })

  it('accepts an extra host that the caller binds explicitly', () => {
    expect(isAllowedRequest({ host: '192.168.1.20:4100' }, ['192.168.1.20'])).toBe(true)
    expect(isAllowedRequest({ host: '192.168.1.20:4100', origin: 'http://192.168.1.20:4100' }, ['192.168.1.20'])).toBe(
      true,
    )
    expect(isAllowedRequest({ host: '192.168.1.21:4100' }, ['192.168.1.20'])).toBe(false)
  })
})

describe('devtools server request guard', () => {
  let staticRoot = ''
  let server: http.Server | null = null
  let port = 0

  beforeAll(async () => {
    staticRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'devtools-guard-'))
    server = createDevtoolsServer({ staticRoot })
    await new Promise<void>((resolve) => server!.listen(0, '127.0.0.1', resolve))
    port = (server.address() as { port: number }).port
  })

  afterAll(async () => {
    await new Promise<void>((resolve) => server?.close(() => resolve()))
    await fs.rm(staticRoot, { recursive: true, force: true })
  })

  function send(
    method: string,
    requestPath: string,
    headers: Record<string, string>,
  ): Promise<{ status: number }> {
    return new Promise((resolve, reject) => {
      const request = http.request(
        { host: '127.0.0.1', port, method, path: requestPath, headers },
        (response) => {
          response.resume()
          response.on('end', () => resolve({ status: response.statusCode ?? 0 }))
        },
      )
      request.on('error', reject)
      request.end()
    })
  }

  it('answers 403 to a foreign Host on the SPA and the API paths', async () => {
    expect((await send('GET', '/', { Host: 'evil.example:5174' })).status).toBe(403)
    expect((await send('GET', '/stackemic/version', { Host: 'evil.example:5174' })).status).toBe(403)
  })

  it('answers 403 to a foreign Origin even on a loopback Host', async () => {
    const status = (
      await send('GET', '/stackemic/version', {
        Host: `127.0.0.1:${port}`,
        Origin: 'http://evil.example',
      })
    ).status
    expect(status).toBe(403)
  })

  it('serves the API to a loopback Host', async () => {
    expect((await send('GET', '/stackemic/version', { Host: `127.0.0.1:${port}` })).status).toBe(200)
  })
})
