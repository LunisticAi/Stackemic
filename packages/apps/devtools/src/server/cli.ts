#!/usr/bin/env node
import process from 'node:process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { createDevtoolsServer } from './server.js'
import { DEVTOOLS_VERSION } from './version.js'

export type CliOptions = { host: string; port: number }
export type CliAction = CliOptions | { action: 'help' | 'version' }

const loopbackHosts = new Set(['127.0.0.1', 'localhost', '::1'])

export function isCliEntrypoint(entrypoint: string | undefined, modulePath = fileURLToPath(import.meta.url)): boolean {
  if (!entrypoint) return false
  const entryName = path.basename(entrypoint).toLowerCase()
  return entryName === path.basename(modulePath).toLowerCase() || entryName === 'stackemic-devtools'
}

export function parseCliArgs(args: string[]): CliAction {
  let host = '127.0.0.1'
  let port = 5174
  let allowRemote = false
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index]
    if (arg === '--help' || arg === '-h') return { action: 'help' }
    if (arg === '--version' || arg === '-v') return { action: 'version' }
    if (arg === '--host') {
      const value = args[++index]
      if (!value || value.startsWith('-')) throw new Error('host requires a value')
      host = value
      continue
    }
    if (arg === '--port') {
      const value = Number(args[++index])
      if (!Number.isInteger(value) || value < 0 || value > 65535) throw new Error('port must be an integer between 0 and 65535')
      port = value
      continue
    }
    if (arg === '--allow-remote') {
      allowRemote = true
      continue
    }
    throw new Error(`unknown option: ${arg}`)
  }
  if (!loopbackHosts.has(host) && !allowRemote) {
    throw new Error('non-loopback host requires --allow-remote')
  }
  return { host, port }
}

export function cli(argv = process.argv.slice(2)): void {
  const action = parseCliArgs(argv)
  if ('action' in action) {
    process.stdout.write(
      action.action === 'version'
        ? `${DEVTOOLS_VERSION}\n`
        : 'Usage: stackemic-devtools [--host HOST] [--port PORT] [--allow-remote]\n',
    )
    return
  }
  const displayHost = action.host.includes(':') ? `[${action.host}]` : action.host
  const server = createDevtoolsServer({ allowedHosts: [displayHost] })
  server.listen(action.port, action.host, () => {
    const address = server.address()
    const port = address && typeof address !== 'string' ? address.port : action.port
    process.stdout.write(`Stackemic DevTools listening on http://${displayHost}:${port}\n`)
  })
}

if (isCliEntrypoint(process.argv[1])) {
  try {
    cli()
  } catch (error: unknown) {
    process.stderr.write(`stackemic-devtools: ${error instanceof Error ? error.message : String(error)}\n`)
    process.exitCode = 2
  }
}
