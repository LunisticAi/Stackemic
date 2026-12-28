import path from 'node:path'

import { sync } from './sync.js'

export interface AutoSyncOptions {
  outputDir: string
  artifactUrl?: string
  artifactsFile?: string
}

const isNodeEnvironment = () => typeof process !== 'undefined' && !!process.versions?.node

export async function ensureGeneratedClient(options: AutoSyncOptions): Promise<void> {
  if (!isNodeEnvironment()) return
  if (typeof window !== 'undefined') return
  if ((process.env?.STACKEMIC_DISABLE_AUTO_SYNC ?? '0') === '1') return

  await sync({
    outDir: path.resolve(options.outputDir),
    artifactUrl: options.artifactUrl,
    artifactsFile: options.artifactsFile
      ? path.resolve(options.artifactsFile)
      : undefined,
    watch: false,
  })
}
