import { vi } from 'vitest'

/** `clients.json` index that points the default client at one artifact file. */
export const CLIENTS_INDEX = {
  version: 1,
  default: 'demo',
  clients: { demo: 'stackemic.artifacts.json' },
}

/**
 * Mock members of `src/cache.js` for a cache whose default client artifact is `next()`.
 *
 * `loadArtifactJson` serves the `clients` index; `readJsonFile` serves the client artifact.
 */
export function clientsCacheMock(next: () => unknown, index: unknown = CLIENTS_INDEX) {
  return {
    loadArtifactJson: vi.fn(async (_project: unknown, kind: string) =>
      kind === 'clients' ? index : null,
    ),
    readJsonFile: vi.fn(async () => next()),
  }
}
