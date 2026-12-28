import fs from 'node:fs/promises'
import path from 'node:path'

export const DEFAULT_ARTIFACT_FILE = 'stackemic.artifacts.json'

/** Meta entry that registers the `clients.json` index of a project cache. */
export const CLIENTS_META_ARTIFACTS = {
  clients: { path: 'clients.json', type: 'json', written_at: '2026-01-01T00:00:00Z' },
}

/**
 * Write the `clients.json` index of a project cache directory.
 *
 * `clients` maps each client name to its artifact file, relative to the directory.
 */
export async function writeClientsIndex(
  projectDir: string,
  clients: Record<string, string> = { default: DEFAULT_ARTIFACT_FILE },
  defaultName = Object.keys(clients)[0] ?? 'default',
): Promise<void> {
  await fs.mkdir(projectDir, { recursive: true })
  await fs.writeFile(
    path.join(projectDir, 'clients.json'),
    JSON.stringify({ version: 1, default: defaultName, clients }),
    'utf8',
  )
}
