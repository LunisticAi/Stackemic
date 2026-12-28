import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import fs from 'node:fs/promises'
import path from 'node:path'

import { parseCliArgs } from '../src/server/cli'
import { isCliEntrypoint } from '../src/server/cli'
import { createDevtoolsServer } from '../src/server/server'
import { DEVTOOLS_VERSION } from '../src/server/version'

describe('published devtools runtime', () => {
  it('uses loopback defaults and supports host, port, help, and version flags', () => {
    expect(parseCliArgs([])).toEqual({ host: '127.0.0.1', port: 5174 })
    expect(parseCliArgs(['--host', '0.0.0.0', '--port', '4100', '--allow-remote'])).toEqual({
      host: '0.0.0.0',
      port: 4100,
    })
    expect(parseCliArgs(['--help'])).toEqual({ action: 'help' })
    expect(parseCliArgs(['--version'])).toEqual({ action: 'version' })
    expect(() => parseCliArgs(['--host'])).toThrow('host requires a value')
    expect(() => parseCliArgs(['--host', '0.0.0.0'])).toThrow(
      'non-loopback host requires --allow-remote',
    )
    expect(() => parseCliArgs(['--port', 'invalid'])).toThrow(
      'port must be an integer between 0 and 65535',
    )
    expect(isCliEntrypoint('/tmp/cli.js', '/tmp/cli.js')).toBe(true)
    expect(isCliEntrypoint('C:\\tools\\cli.js', 'C:\\tools\\cli.js')).toBe(true)
    expect(isCliEntrypoint('/tmp/stackemic-devtools', '/tmp/cli.js')).toBe(true)
    const metadata = JSON.parse(
      readFileSync(path.join(process.cwd(), 'package.json'), 'utf8'),
    ) as { version: string }
    expect(DEVTOOLS_VERSION).toBe(metadata.version)
  })

  it('serves the built SPA and Stackemic API from one Node server', async () => {
    const staticRoot = await fs.mkdtemp(path.join(process.cwd(), '.tmp-runtime-'))
    await fs.writeFile(path.join(staticRoot, 'index.html'), '<!doctype html><title>DevTools</title>')
    const server = createDevtoolsServer({ staticRoot })
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
    const address = server.address()
    if (!address || typeof address === 'string') throw new Error('server did not bind')
    try {
      const page = await fetch(`http://127.0.0.1:${address.port}/some/client/route`)
      expect(page.status).toBe(200)
      expect(await page.text()).toContain('<title>DevTools</title>')
      const version = await fetch(`http://127.0.0.1:${address.port}/stackemic/version`)
      expect(version.status).toBe(200)
      const payload = (await version.json()) as { name: string }
      expect(payload.name).toBe('@lunisticai/stackemic-devtools')
    } finally {
      await new Promise<void>((resolve, reject) => server.close((error) => (error ? reject(error) : resolve())))
      await fs.rm(staticRoot, { recursive: true, force: true })
    }
  })

  it.runIf(process.platform !== 'win32')('does not serve files through escaping symlinks', async () => {
    const staticRoot = await fs.mkdtemp(path.join(process.cwd(), '.tmp-runtime-'))
    const secretRoot = await fs.mkdtemp(path.join(process.cwd(), '.tmp-secret-'))
    await fs.writeFile(path.join(staticRoot, 'index.html'), '<!doctype html><title>DevTools</title>')
    await fs.writeFile(path.join(secretRoot, 'secret.txt'), 'outside secret')
    await fs.symlink(path.join(secretRoot, 'secret.txt'), path.join(staticRoot, 'secret.txt'))
    const server = createDevtoolsServer({ staticRoot })
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
    const address = server.address()
    if (!address || typeof address === 'string') throw new Error('server did not bind')
    try {
      const response = await fetch(`http://127.0.0.1:${address.port}/secret.txt`)
      expect(await response.text()).not.toContain('outside secret')
    } finally {
      await new Promise<void>((resolve, reject) =>
        server.close((error) => (error ? reject(error) : resolve())),
      )
      await Promise.all([
        fs.rm(staticRoot, { recursive: true, force: true }),
        fs.rm(secretRoot, { recursive: true, force: true }),
      ])
    }
  })
})
