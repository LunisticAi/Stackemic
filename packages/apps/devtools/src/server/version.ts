import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

type PackageMetadata = { version?: unknown }

function readPackageVersion(): string {
  let packagePath = path.join(process.cwd(), 'package.json')
  try {
    packagePath = fileURLToPath(new URL('../../package.json', import.meta.url))
  } catch {
    // Vitest rewrites import.meta.url to a non-file URL. The package root is cwd there.
  }
  const metadata = JSON.parse(fs.readFileSync(packagePath, 'utf8')) as PackageMetadata
  if (typeof metadata.version !== 'string' || !metadata.version) {
    throw new Error(`missing package version in ${packagePath}`)
  }
  return metadata.version
}

export const DEVTOOLS_VERSION = readPackageVersion()
