import { assertStrictArtifactV3 } from './strict.js';
import type { StackemicClientArtifacts } from './types.js';

export interface StrictArtifactsFetchResult {
  status: number;
  etag: string | null;
  lastModified: string | null;
  artifacts: StackemicClientArtifacts | null;
}

const LOOPBACK_HOSTNAMES = new Set(['localhost', '127.0.0.1', '[::1]']);

/** Remote artifacts must come over https; plain http is accepted only for loopback hosts. */
export function assertArtifactUrlAllowed(url: string): void {
  const parsed = new URL(url);
  if (parsed.protocol === 'https:') return;
  if (parsed.protocol === 'http:' && LOOPBACK_HOSTNAMES.has(parsed.hostname)) return;
  throw new Error('artifact URL must use https: or a loopback http: host');
}

/**
 * Parse a response body as JSON. When expectedSha256 is set, the raw bytes must match
 * that digest before they are parsed.
 */
export async function readVerifiedJson(
  response: Response,
  expectedSha256: string | undefined,
  parseErrorMessage: string,
): Promise<unknown> {
  if (expectedSha256 === undefined) {
    try {
      return await response.json();
    } catch {
      throw new Error(parseErrorMessage);
    }
  }
  const body = await response.arrayBuffer();
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', body));
  const actual = Array.from(digest, (byte) => byte.toString(16).padStart(2, '0')).join('');
  if (actual !== expectedSha256.trim().toLowerCase()) {
    throw new Error('artifact SHA-256 digest does not match the expected digest');
  }
  try {
    return JSON.parse(new TextDecoder().decode(body));
  } catch {
    throw new Error(parseErrorMessage);
  }
}

export async function fetchStrictArtifactsFromUrl(
  url: string,
  init: RequestInit & { allowNotModified?: boolean; expectedSha256?: string } = {},
): Promise<StrictArtifactsFetchResult> {
  assertArtifactUrlAllowed(url);
  const { allowNotModified = false, expectedSha256, headers, ...rest } = init;
  const response = await fetch(url, {
    method: 'GET',
    credentials: 'omit',
    cache: 'no-store',
    headers,
    ...rest,
  });
  const etag = response.headers.get('etag');
  const lastModified = response.headers.get('last-modified');
  if (allowNotModified && response.status === 304) {
    return {
      status: response.status,
      etag,
      lastModified,
      artifacts: null,
    };
  }
  if (!response.ok) {
    throw new Error(`Unable to fetch strict artifact: ${response.status}`);
  }

  const raw = await readVerifiedJson(response, expectedSha256, 'Unable to parse strict artifact payload');
  assertStrictArtifactV3(raw);
  return {
    status: response.status,
    etag,
    lastModified,
    artifacts: raw,
  };
}

export async function loadStrictArtifactsFromUrl(
  url: string,
  options: { expectedSha256?: string } = {},
): Promise<StackemicClientArtifacts> {
  const result = await fetchStrictArtifactsFromUrl(url, { expectedSha256: options.expectedSha256 });
  if (!result.artifacts) {
    throw new Error('Unable to fetch strict artifact payload');
  }
  return result.artifacts;
}
