import { createStackemicClient } from './bundle.js';
import { assertArtifactUrlAllowed, readVerifiedJson } from './artifacts.js';
import { assertStrictArtifactV3 } from './strict.js';
import type { StackemicClientOptions } from './runtime.js';
import type { StackemicClientArtifacts } from './types.js';

const DEFAULT_ARTIFACTS_ENDPOINT = '/stackemic/artifacts';

type QueryValue = string | number | boolean | null | undefined;

export interface LoadStrictArtifactsOptions {
  endpoint?: string;
  query?: Record<string, QueryValue>;
  fetchImpl?: typeof fetch;
  requestInit?: Omit<RequestInit, 'body'>;
  /** Hex SHA-256 digest that the response body must have. */
  expectedSha256?: string;
}

export interface CreateArtifactsStackemicClientOptions
  extends LoadStrictArtifactsOptions {
  clientOptions?: StackemicClientOptions;
}

function buildArtifactsUrl(
  endpoint: string,
  query?: Record<string, QueryValue>
): string {
  if (!query || Object.keys(query).length === 0) return endpoint;
  const searchParams = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value == null) continue;
    searchParams.set(key, String(value));
  }
  const suffix = searchParams.toString();
  if (!suffix) return endpoint;
  const separator = endpoint.includes('?') ? '&' : '?';
  return `${endpoint}${separator}${suffix}`;
}

export async function loadStrictArtifactsV3(
  options: LoadStrictArtifactsOptions = {}
): Promise<StackemicClientArtifacts> {
  const endpoint = options.endpoint || DEFAULT_ARTIFACTS_ENDPOINT;
  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (!fetchImpl) {
    throw new Error('A fetch implementation is required to load Stackemic artifacts');
  }

  const url = buildArtifactsUrl(endpoint, options.query);
  // A relative endpoint resolves against the page origin, so only absolute URLs can leave it.
  assertArtifactUrlAllowed(new URL(url, globalThis.location?.href ?? 'http://localhost/').href);
  const response = await fetchImpl(url, {
    method: 'GET',
    credentials: 'omit',
    cache: 'no-store',
    ...options.requestInit,
  });

  if (!response.ok) {
    throw new Error(`Failed to load Stackemic artifacts: ${response.status}`);
  }

  const payload = await readVerifiedJson(
    response,
    options.expectedSha256,
    'Invalid JSON payload received from Stackemic artifacts endpoint',
  );

  assertStrictArtifactV3(payload);
  return payload as StackemicClientArtifacts;
}

export async function createArtifactsStackemicClient(
  options: CreateArtifactsStackemicClientOptions = {}
) {
  const artifacts = await loadStrictArtifactsV3(options);
  return createStackemicClient(artifacts, options.clientOptions ?? {});
}
