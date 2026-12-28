import type { StackemicClientPlugin } from './sdk/plugin.js'

export interface CacheArtifactMeta {
  path: string;
  source_path?: string | null;
  type?: string;
  updated_at?: string;
  written_at?: string;
}

export interface CacheMeta {
  artifacts: Record<string, CacheArtifactMeta>;
  updated_at?: string;
  project_root?: string;
  project_key?: string;
}

export interface CachedProject {
  directory: string;
  meta: CacheMeta;
}

export interface SyncOptions {
  outDir: string;
  watch?: boolean;
  artifactUrl?: string;
  artifactsFile?: string;
  projectKey?: string;
  /** Named client that `clients.py` declares; the default client when omitted. */
  client?: string;
  plugins?: readonly StackemicClientPlugin[];
  /** Also write a runtime client module: `client.mjs` (esm) or `client.cjs` (cjs). */
  emitModule?: 'esm' | 'cjs';
  /** Compare the output directory with the expected files and write nothing. */
  check?: boolean;
  /** Hex SHA-256 digest that the artifact body fetched from artifactUrl must have. */
  expectedSha256?: string;
}
