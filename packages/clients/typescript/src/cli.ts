#!/usr/bin/env node
import fs from 'node:fs/promises'
import fsSync from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

import { sync } from './sync.js'
import { watchStackemicClient } from './watch.js'
import type { SyncOptions } from './node-types.js'

function printHelp(): void {
  console.log(`Usage: stackemic-client [command] [options]

Commands:
  sync                  Generate or refresh the Stackemic TypeScript client (default)
  dev                   Run in watch mode, polling the artifact source
  eject                 Write strict stackemic.artifacts.json to disk (non-watch)

Options:
  --out <dir>           Output directory for generated files (default: ./stackemic-client)
  --watch               Watch mode (polling for --artifact-url, file-watch for --artifacts-file)
  --project <key>       Load strict artifacts from the local Stackemic cache for a projectKey
  --client <name>       Named client that clients.py declares (default: the default client)
  --artifact-url <url>  Runtime artifacts endpoint (default: http://127.0.0.1:8000/_stackemic/artifacts)
  --artifacts-file <p>  Offline strict artifacts file path
  --emit-module <fmt>   Also write a runtime client module: esm (client.mjs) or cjs (client.cjs)
  --check               Exit 1 when the output directory differs from the artifacts; write nothing
  --help                Show this help message
  --version             Show package version
`)
}

function parseArgs(argv: string[]): {
  command: string
  options: SyncOptions
  flags: Record<string, boolean>
} {
  const args = [...argv]
  const options: SyncOptions = {
    outDir: path.resolve(process.cwd(), 'stackemic-client'),
    watch: false,
  }
  const flags: Record<string, boolean> = {}
  let command = 'sync'

  while (args.length) {
    const token = args.shift()!
    if (!token.startsWith('-') && command === 'sync') {
      command = token
      continue
    }

    switch (token) {
      case '--out':
        options.outDir = path.resolve(process.cwd(), args.shift() ?? 'stackemic-client')
        break
      case '--watch':
        options.watch = true
        break
      case '--project':
        options.projectKey = args.shift() ?? ''
        break
      case '--client':
        options.client = args.shift() ?? ''
        break
      case '--artifact-url':
        options.artifactUrl = args.shift() ?? ''
        break
      case '--artifacts-file':
        options.artifactsFile = path.resolve(process.cwd(), args.shift() ?? '')
        break
      case '--emit-module': {
        const format = args.shift() ?? ''
        if (format !== 'esm' && format !== 'cjs') {
          throw new Error(`--emit-module expects esm or cjs, got: ${format || '(none)'}`)
        }
        options.emitModule = format
        break
      }
      case '--check':
        options.check = true
        break
      case '--help':
        flags.help = true
        break
      case '--version':
        flags.version = true
        break
      default:
        throw new Error(`Unknown option: ${token}`)
    }
  }

  if (options.client !== undefined && !options.client.trim()) {
    throw new Error('--client needs a client name')
  }
  if (options.client && options.artifactsFile && !options.projectKey && !options.artifactUrl) {
    throw new Error('--client needs --project or --artifact-url')
  }

  return { command, options, flags }
}

async function readPackageVersion(): Promise<string> {
  const pkgPath = new URL('../package.json', import.meta.url)
  const data = await fs.readFile(pkgPath, 'utf8')
  const parsed = JSON.parse(data)
  return parsed.version ?? '0.0.0'
}

export async function main(argv: string[]): Promise<number> {
  try {
    const { command, options, flags } = parseArgs(argv)

    if (flags.help) {
      printHelp()
      return 0
    }
    if (flags.version) {
      console.log(await readPackageVersion())
      return 0
    }

    if (command === 'dev') {
      options.watch = true
    } else if (command !== 'sync' && command !== 'eject') {
      throw new Error(`Unknown command: ${command}`)
    }

    if (options.check && (options.watch || command !== 'sync')) {
      throw new Error('--check runs only with the sync command, without watch mode')
    }

    if (options.watch) {
      watchStackemicClient(options)
      return 0
    }

    const result = await sync(options, { mode: command === 'eject' ? 'eject' : 'sync' })
    return options.check && result.changed ? 1 : 0
  } catch (error) {
    console.error('[stackemic-client]', (error as Error).message ?? error)
    return 1
  }
}

function realpathOrResolve(filePath: string): string {
  try {
    return fsSync.realpathSync(filePath)
  } catch {
    return path.resolve(filePath)
  }
}

const invokedPath = process.argv[1] ? realpathOrResolve(process.argv[1]) : ''
const modulePath = realpathOrResolve(fileURLToPath(import.meta.url))

if (modulePath === invokedPath) {
  void main(process.argv.slice(2)).then((code) => {
    if (code !== 0) process.exit(code)
  })
}
