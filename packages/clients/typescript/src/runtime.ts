import type { StackemicConnectionState, StackemicWebSocketOptions } from './websocket.js';
import { websocketUrl } from './websocket.js';
export { StackemicWebSocketError } from './websocket.js';
export type { StackemicSubscription, StackemicSubscriptionOptions, StackemicConnectionState, StackemicWebSocketOptions, StackemicWebSocketMethod } from './websocket.js';
import type { FromSchema } from 'json-schema-to-ts';
import {
  createStackemicEventStream,
  StackemicStreamError,
} from './sse.js';
import type {
  StackemicEventStream,
  StackemicStreamEvent,
} from './sse.js';

export {
  StackemicStreamError,
};
export type {
  StackemicEventStream,
  StackemicStreamEvent,
};

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface StackemicEndpointSpec {
  id: string;
  method: HttpMethod | 'WEBSOCKET';
  path: string;
  pathParams: readonly string[];
  queryParams: readonly string[];
  queryParamSchemas?: Readonly<Record<string, unknown>>;
  hasBody: boolean;
  summary?: string | null;
  active?: boolean;
  inactiveErrorCode?: string | null;
  inactiveReasonCodes?: readonly string[];
  successStatus?: string | null;
  requestSchema?: unknown;
  responseSchema?: unknown;
  responseTransport: 'json' | 'text' | 'sse' | 'binary' | 'websocket';
  streamItemSchema?: unknown;
  requestRequired?: boolean;
  idempotency?: {
    enabled: true;
    scope: 'root' | 'application' | 'tenant' | 'workspace' | 'principal';
    ttl_seconds?: number;
  };
}

export type StackemicEndpointMap = Record<string, StackemicEndpointSpec>;

export interface StackemicClientOptions {
  websocket?: StackemicWebSocketOptions;
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  defaultHeaders?: Record<string, string>;
  timeoutMs?: number;
  allowInsecureHttp?: boolean;
  allowBodyOnGet?: boolean;
  idempotencyKeyFactory?: (context: {
    id: PropertyKey;
    spec: StackemicEndpointSpec;
    init: unknown;
  }) => string;
  interceptors?: {
    beforeRequest?: <TMap extends StackemicEndpointMap, TId extends keyof TMap>(
      ctx: {
        id: TId;
        spec: TMap[TId];
        init: StackemicRequestInitFor<TMap, TId> | undefined;
        attempt: number;
      }
    ) => StackemicRequestInitFor<TMap, TId> | undefined | void;
    afterResponse?: <TMap extends StackemicEndpointMap, TId extends keyof TMap>(
      ctx: {
        id: TId;
        spec: TMap[TId];
        url: string;
        response: Response;
        attempt: number;
      }
    ) => void | Promise<void>;
    onError?: <TMap extends StackemicEndpointMap, TId extends keyof TMap>(
      ctx: {
        id: TId;
        spec: TMap[TId];
        url: string;
        error: unknown;
        attempt: number;
      }
    ) => void | Promise<void>;
  };
  /**
   * Wait while the runtime starts. A request is sent again only when it did not
   * run: the runtime answered 503 runtime_not_ready, the connection was refused,
   * or an idempotent request failed before any response. `false` fails fast.
   */
  startup?: false | {
    timeoutMs?: number; // default 30000
  };
  retry?: {
    attempts?: number; // total attempts including first
    statuses?: number[]; // e.g., [429, 500, 502, 503, 504]
    methods?: HttpMethod[]; // defaults to GET, PUT, DELETE
    baseDelayMs?: number; // default 100ms
    maxDelayMs?: number; // default 1500ms
  };
}

export interface StackemicClient<
  TMap extends StackemicEndpointMap,
  TSchemas = Readonly<Record<string, unknown>>
> {
  request<TId extends keyof TMap>(
    id: TId,
    init?: StackemicRequestInitFor<TMap, TId>
  ): Promise<StackemicEndpointResult<TMap, TId, TSchemas>>;
  resolve<TId extends keyof TMap>(id: TId): TMap[TId];
  endpoints: readonly TMap[keyof TMap][];
  url<TId extends keyof TMap>(id: TId, init?: StackemicRequestInitFor<TMap, TId>): string;
  readonly connection: StackemicHttpConnection;
}

/**
 * The runtime connection seen by an HTTP client, from the outcome of its requests.
 * It uses the WebSocket state names; HTTP never reports `closed`.
 */
export interface StackemicHttpConnection {
  readonly state: StackemicConnectionState;
  /** Returns a function that removes the listener. */
  onStateChange(listener: (state: StackemicConnectionState) => void): () => void;
}

export const DEFAULT_STARTUP_TIMEOUT_MS = 30_000;
const RUNTIME_NOT_READY = 'runtime_not_ready';
const RUNTIME_STARTUP_FAILED = 'runtime_startup_failed';

type PathParamsFor<T extends readonly string[]> = T[number] extends never
  ? Record<string, never>
  : { [K in T[number]]: string | number };

type QueryScalar = string | number | boolean;

type QueryValue = QueryScalar | readonly QueryScalar[] | Record<string, unknown> | null | undefined;

type QueryParamsFor<T extends readonly string[]> = Partial<Record<T[number], QueryValue>>;

type BodyField<T extends boolean> = T extends true ? { body: unknown } : { body?: never };

type PathParamsField<T extends readonly string[]> = T[number] extends never
  ? { pathParams?: undefined }
  : { pathParams: PathParamsFor<T> };

type StackemicRequestInitBase = Omit<RequestInit, 'body'> & {
  headers?: Record<string, string>;
  timeoutMs?: number;
};

export type StackemicRequestInitFor<
  TMap extends StackemicEndpointMap,
  TId extends keyof TMap
> = StackemicRequestInitBase &
  PathParamsField<TMap[TId]['pathParams']> & {
    query?: QueryParamsFor<TMap[TId]['queryParams']>;
  } &
  BodyField<TMap[TId]['hasBody']>;

type StackemicSchemaDocument<TSchema, TSchemas> =
  TSchema & {
    readonly components: {
      readonly schemas: TSchemas;
    };
  };

export type StackemicSchemaType<TSchema, TSchemas> =
  TSchema extends Record<string, unknown>
    ? FromSchema<
        StackemicSchemaDocument<TSchema, TSchemas>,
        { keepDefaultedPropertiesOptional: true }
      >
    : unknown;

export type StackemicEndpointResult<
  TMap extends StackemicEndpointMap,
  TId extends keyof TMap,
  TSchemas = Readonly<Record<string, unknown>>
> = TMap[TId]['responseTransport'] extends 'sse'
  ? StackemicEventStream<
      StackemicSchemaType<TMap[TId]['streamItemSchema'], TSchemas>
    >
  : TMap[TId]['successStatus'] extends '204'
    ? undefined
    : TMap[TId]['responseTransport'] extends 'binary'
      ? ArrayBuffer
      : TMap[TId]['responseTransport'] extends 'text'
        ? string
        : StackemicSchemaType<TMap[TId]['responseSchema'], TSchemas>;

export type StackemicMethodOptions = Omit<RequestInit, 'body' | 'method'> & {
  headers?: Record<string, string>;
  timeoutMs?: number;
};

export type StackemicMethodWithTypes<TInput, TResult> = {
  (input?: TInput, options?: StackemicMethodOptions): Promise<TResult>;
  url(input?: TInput, options?: StackemicMethodOptions): string;
};

export class StackemicHttpError extends Error {
  readonly status: number;
  readonly url: string;
  readonly method: HttpMethod;
  readonly specId: string;
  readonly bodyText: string;
  readonly code?: string;
  readonly serverMessage?: string;
  readonly fieldErrors: ReadonlyArray<{ code: string; message: string; field?: string }>;
  /** True when the server marks the failure as retryable, such as `database_busy`. */
  readonly retryable: boolean;
  /** The `detail.details` object of the error body, such as `current_revision`; empty when the body has none. */
  readonly details: Readonly<Record<string, unknown>>;
  readonly requestId?: string;
  constructor(opts: { status: number; url: string; method: HttpMethod; specId: string; bodyText: string; requestId?: string }) {
    let detail: Record<string, unknown> = {};
    try {
      const parsed: unknown = JSON.parse(opts.bodyText);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && 'detail' in parsed) {
        const value = (parsed as { detail: unknown }).detail;
        if (value && typeof value === 'object' && !Array.isArray(value)) detail = value as Record<string, unknown>;
      }
    } catch { /* A non-JSON response has no Stackemic detail. */ }
    const serverMessage = typeof detail.message === 'string' ? detail.message : undefined;
    super(`Stackemic request failed (${opts.method} ${opts.url}) ${opts.status}: ${serverMessage ?? opts.bodyText}`);
    this.name = 'StackemicHttpError';
    this.status = opts.status;
    this.url = opts.url;
    this.method = opts.method;
    this.specId = opts.specId;
    this.bodyText = opts.bodyText;
    this.code = typeof detail.code === 'string' ? detail.code : undefined;
    this.serverMessage = serverMessage;
    const details: Record<string, unknown> = detail.details && typeof detail.details === 'object' && !Array.isArray(detail.details)
      ? detail.details as Record<string, unknown>
      : {};
    this.details = Object.freeze({ ...details });
    const errors = details.errors;
    this.fieldErrors = Array.isArray(errors) ? errors.filter((item): item is { code: string; message: string; field?: string } =>
      item !== null && typeof item === 'object' && typeof item.code === 'string' && typeof item.message === 'string'
    ) : [];
    this.retryable = details.retryable === true;
    this.requestId = opts.requestId;
  }
}

export class StackemicAbortError extends Error {
  constructor(message = 'Stackemic request aborted by timeout or signal') {
    super(message);
    this.name = 'StackemicAbortError';
  }
}

export class StackemicNetworkError extends Error {
  readonly causeError?: unknown;
  constructor(message = 'Stackemic network error', cause?: unknown) {
    super(message);
    this.name = 'StackemicNetworkError';
    this.causeError = cause;
  }
}

function displayOrigin(url: string): string {
  try {
    return new URL(url).origin;
  } catch {
    return url;
  }
}

/** The runtime did not become ready within `startup.timeoutMs`. */
export class StackemicStartupTimeoutError extends Error {
  readonly code = RUNTIME_NOT_READY;
  readonly url: string;
  readonly timeoutMs: number;
  readonly causeError?: unknown;
  constructor(opts: { url: string; timeoutMs: number; cause?: unknown }) {
    super(
      `No ready Stackemic runtime at ${displayOrigin(opts.url)} after ${opts.timeoutMs} ms (${RUNTIME_NOT_READY}). Start the backend, or increase startup.timeoutMs.`
    );
    this.name = 'StackemicStartupTimeoutError';
    this.url = opts.url;
    this.timeoutMs = opts.timeoutMs;
    this.causeError = opts.cause;
  }
}

/** The runtime answered runtime_startup_failed: it cannot become ready. */
export class StackemicStartupFailedError extends StackemicHttpError {
  constructor(opts: { status: number; url: string; method: HttpMethod; specId: string; bodyText: string; requestId?: string }) {
    super(opts);
    this.name = 'StackemicStartupFailedError';
    this.message = `Stackemic runtime startup failed (${opts.method} ${opts.url}). Read the backend log for the startup error.`;
  }
}

function startupCode(status: number, bodyText: string): string | undefined {
  if (status !== 503) return undefined;
  try {
    const detail = (JSON.parse(bodyText) as { detail?: { code?: unknown } } | null)?.detail;
    return typeof detail?.code === 'string' ? detail.code : undefined;
  } catch {
    return undefined;
  }
}

function retryAfterMs(response: Response): number | null {
  const value = response.headers.get('retry-after');
  if (value === null || !/^\d+$/.test(value.trim())) return null;
  return Number(value.trim()) * 1000;
}

function connectionRefused(error: unknown): boolean {
  let current: unknown = error;
  for (let depth = 0; depth < 5 && current && typeof current === 'object'; depth += 1) {
    if ((current as { code?: unknown }).code === 'ECONNREFUSED') return true;
    current = (current as { cause?: unknown }).cause;
  }
  return false;
}

function abortableSleep(ms: number, signal: AbortSignal | undefined): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new StackemicAbortError());
      return;
    }
    const onAbort = () => {
      clearTimeout(timer);
      reject(new StackemicAbortError());
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

function createHttpConnection(): {
  connection: StackemicHttpConnection;
  transition(next: StackemicConnectionState): void;
} {
  let state: StackemicConnectionState = 'connecting';
  const listeners = new Set<(state: StackemicConnectionState) => void>();
  return {
    connection: {
      get state() {
        return state;
      },
      onStateChange(listener) {
        listeners.add(listener);
        return () => {
          listeners.delete(listener);
        };
      },
    },
    transition(next) {
      if (next === state) return;
      state = next;
      for (const listener of [...listeners]) {
        try {
          listener(next);
        } catch (error) {
          // A listener failure must not change the request outcome.
          queueMicrotask(() => {
            throw error;
          });
        }
      }
    },
  };
}

function normaliseBaseUrl(baseUrl: string): string {
  return baseUrl.replace(/\/$/, '');
}

function assertSecureBaseUrl(baseUrl: string, allowInsecureHttp = false): void {
  if (allowInsecureHttp) return;
  if (!baseUrl) return;
  const u = new URL(
    baseUrl,
    typeof window === 'undefined' ? 'http://localhost' : window.location.origin
  );
  const isLocalhost = ['localhost', '127.0.0.1', '::1'].includes(u.hostname);
  if (typeof window !== 'undefined' && u.protocol === 'http:' && !isLocalhost) {
    throw new Error('Insecure HTTP baseUrl is forbidden in browser mode (use HTTPS)');
  }
}

function extractBasePath(baseUrl: string): string {
  try {
    const u = new URL(baseUrl, baseUrl.startsWith('http') ? undefined : 'http://stackemic.local');
    return u.pathname.replace(/\/$/, '') || '';
  } catch {
    return baseUrl.startsWith('/') ? baseUrl.replace(/\/$/, '') : '';
  }
}

function buildUrl<TMap extends StackemicEndpointMap, TId extends keyof TMap>(
  spec: TMap[TId],
  baseUrl: string,
  basePath: string,
  init?: StackemicRequestInitFor<TMap, TId>
): string {
  let path = spec.path;
  if (basePath && path.startsWith(basePath)) {
    path = path.slice(basePath.length) || '/';
  }
  if (!path.startsWith('/')) {
    path = `/${path}`;
  }
  const params = init?.pathParams as Record<string, string | number> | undefined;
  if (spec.pathParams.length) {
    if (!params) {
      throw new Error(`Missing path parameters for ${spec.id}`);
    }
    for (const key of spec.pathParams) {
      if (!(key in params)) {
        throw new Error(`Missing path parameter ${key} for ${spec.id}`);
      }
      path = path.replace(`{${key}}`, encodeURIComponent(String(params[key])));
    }
  }
  const search = new URLSearchParams();
  const query = init?.query as Record<string, QueryValue> | undefined;
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null) continue;
      if (querySchemaUsesJsonEncoding(spec.queryParamSchemas?.[key])) {
        search.append(key, JSON.stringify(value));
        continue;
      }
      if (Array.isArray(value)) {
        // The query string has no form for an empty list: the endpoint default applies.
        for (const item of value) {
          if (!isQueryScalar(item)) {
            throw new Error(
              `Query parameter ${key} for ${spec.id} must contain only scalar items`
            );
          }
          search.append(key, String(item));
        }
        continue;
      }
      if (!isQueryScalar(value)) {
        throw new Error(
          `Query parameter ${key} for ${spec.id} must be a scalar value`
        );
      }
      search.append(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `${baseUrl}${path}?${qs}` : `${baseUrl}${path}`;
}

function isQueryScalar(value: unknown): value is QueryScalar {
  return ['string', 'number', 'boolean'].includes(typeof value);
}

function querySchemaUsesJsonEncoding(schema: unknown): boolean {
  return Boolean(schema && typeof schema === 'object' && !Array.isArray(schema)
    && (schema as Record<string, unknown>)['x-stackemic-query-encoding'] === 'json');
}

function isBodyInit(value: unknown): value is BodyInit {
  if (value == null) return false;
  const g = globalThis as any;
  if (value instanceof ArrayBuffer || ArrayBuffer.isView(value)) return true;
  const constructors = [
    typeof g.Blob !== 'undefined' ? g.Blob : undefined,
    typeof g.FormData !== 'undefined' ? g.FormData : undefined,
    typeof g.URLSearchParams !== 'undefined' ? g.URLSearchParams : undefined,
    typeof g.ReadableStream !== 'undefined' ? g.ReadableStream : undefined,
    typeof g.File !== 'undefined' ? g.File : undefined,
    typeof g.Request !== 'undefined' ? g.Request : undefined
  ].filter(Boolean) as Array<new (...args: any[]) => any>;
  for (const Ctor of constructors) {
    if (value instanceof Ctor) return true;
  }
  return typeof value === 'string';
}

function headerValue(headers: Record<string, string>, target: string): string | undefined {
  const normalizedTarget = target.toLowerCase();
  return Object.entries(headers).reverse().find(
    ([name]) => name.toLowerCase() === normalizedTarget
  )?.[1];
}

export function createClientFactory<
  TMap extends StackemicEndpointMap,
  TSchemas = Readonly<Record<string, unknown>>
>(map: TMap) {
  const endpoints: TMap[keyof TMap][] = [];
  for (const key of Object.keys(map) as Array<keyof TMap>) {
    endpoints.push(map[key]);
  }
  return function createStackemicClient(
    options: StackemicClientOptions = {}
  ): StackemicClient<TMap, TSchemas> {
    const base = normaliseBaseUrl(options.baseUrl ?? '');
    assertSecureBaseUrl(base, options.allowInsecureHttp === true);
    const basePath = extractBasePath(base);
    const fetchImpl = options.fetchImpl ?? globalThis.fetch;
    if (!fetchImpl) {
      throw new Error('A fetch implementation is required to use stackemic-client');
    }

    const retryCfg = {
      attempts: Math.max(1, options.retry?.attempts ?? 1),
      statuses: options.retry?.statuses ?? [429, 500, 502, 503, 504],
      methods: options.retry?.methods ?? ['GET', 'PUT', 'DELETE'],
      baseDelayMs: options.retry?.baseDelayMs ?? 100,
      maxDelayMs: options.retry?.maxDelayMs ?? 1500
    };
    const startupTimeoutMs = options.startup === false
      ? null
      : Math.max(0, options.startup?.timeoutMs ?? DEFAULT_STARTUP_TIMEOUT_MS);
    const { connection, transition } = createHttpConnection();

    function markNotReached(): void {
      transition(connection.state === 'open' || connection.state === 'reconnecting' ? 'reconnecting' : 'connecting');
    }

    // A request that may have reached the runtime is sent again only when it
    // is idempotent, as for retries.
    function isRepeatable(spec: StackemicEndpointSpec, headers: Record<string, string>): boolean {
      if (['POST', 'PATCH'].includes(spec.method)) {
        return spec.idempotency?.enabled === true && Boolean(String(headerValue(headers, 'idempotency-key') ?? '').trim());
      }
      return spec.method !== 'WEBSOCKET';
    }

    function shouldRetry(
      spec: StackemicEndpointSpec,
      status: number,
      attempt: number,
      headers: Record<string, string>
    ): boolean {
      if (spec.method === 'WEBSOCKET' || attempt >= retryCfg.attempts) return false;
      if (!retryCfg.methods.includes(spec.method)) return false;
      if (status !== 0 && !retryCfg.statuses.includes(status)) return false;
      if (['POST', 'PATCH'].includes(spec.method)) {
        const idempotencyKey = headerValue(headers, 'idempotency-key');
        if (spec.idempotency?.enabled !== true || !String(idempotencyKey ?? '').trim()) {
          return false;
        }
      }
      return true;
    }

    function sleep(ms: number): Promise<void> {
      return new Promise((r) => setTimeout(r, ms));
    }

    function backoff(attempt: number): number {
      const exp = Math.min(retryCfg.maxDelayMs, retryCfg.baseDelayMs * Math.pow(2, attempt - 1));
      const jitter = Math.random() * 0.25 * exp;
      return Math.floor(exp + jitter);
    }

    async function request<TId extends keyof TMap>(
      id: TId,
      init?: StackemicRequestInitFor<TMap, TId>
    ): Promise<StackemicEndpointResult<TMap, TId, TSchemas>> {
      const spec = map[id];
      if (!spec) {
        throw new Error(`Unknown Stackemic endpoint: ${String(id)}`);
      }

      if (spec.method === 'WEBSOCKET') throw new Error('WebSocket endpoints require a generated subscription method');

      let attempt = 1;
      let lastError: unknown = null;
      let idempotencyKey = headerValue({
        ...options.defaultHeaders,
        ...((init as any)?.headers ?? {})
      }, 'idempotency-key');
      if (
        spec.idempotency?.enabled === true
        && !String(idempotencyKey ?? '').trim()
        && options.idempotencyKeyFactory
      ) {
        const generated = options.idempotencyKeyFactory({ id, spec, init });
        if (String(generated ?? '').trim()) idempotencyKey = String(generated).trim();
      }
      let startupDeadline: number | null = null;
      let startupWaits = 0;
      // Waits before the request is sent again, or throws when the startup time
      // is used up. Each wait follows an outcome that proves the request did not run.
      async function waitForRuntime(url: string, delayMs: number | null, signal: AbortSignal | undefined, cause: unknown): Promise<void> {
        markNotReached();
        const timeoutMs = startupTimeoutMs as number;
        const now = Date.now();
        startupDeadline ??= now + timeoutMs;
        const remaining = startupDeadline - now;
        if (remaining <= 0) {
          transition('failed');
          throw new StackemicStartupTimeoutError({ url, timeoutMs, cause });
        }
        const delay = delayMs ?? Math.min(1000, 250 * Math.pow(2, startupWaits));
        startupWaits += 1;
        await abortableSleep(Math.min(delay, remaining), signal);
      }

      while (attempt <= retryCfg.attempts) {
        let requestUrl = '';
        let timeoutHandle: any = null;
        let requestHeaders: Record<string, string> = {};
        let requestSignal: AbortSignal | undefined = (init as any)?.signal;
        let fetchRejected = false;
        try {
          // beforeRequest interceptor (may adjust init)
          let effectiveInit = init ?? ({} as any);
          const br = options.interceptors?.beforeRequest as any;
          if (br) {
            const maybe = await br({ id, spec, init: effectiveInit, attempt });
            if (maybe !== undefined) effectiveInit = maybe as typeof effectiveInit;
          }

          const { headers: initHeaders, body, timeoutMs: initTimeoutMs, signal, ...rest } =
            (effectiveInit as any) ?? {};
          requestSignal = signal;
          const headers: Record<string, string> = {
            ...options.defaultHeaders,
            ...(initHeaders ?? {})
          };
          const interceptorKey = headerValue(headers, 'idempotency-key');
          if (
            spec.idempotency?.enabled === true
            && !String(idempotencyKey ?? '').trim()
            && String(interceptorKey ?? '').trim()
          ) {
            idempotencyKey = String(interceptorKey).trim();
          }
          if (spec.idempotency?.enabled === true && String(idempotencyKey ?? '').trim()) {
            for (const name of Object.keys(headers)) {
              if (name.toLowerCase() === 'idempotency-key') delete headers[name];
            }
            headers['Idempotency-Key'] = String(idempotencyKey).trim();
          }
          requestHeaders = headers;
          if (body !== undefined && spec.method === 'GET' && options.allowBodyOnGet !== true) {
            throw new Error(`GET endpoint ${spec.id} does not accept a request body`);
          }
          requestUrl = buildUrl(spec, base, basePath, effectiveInit);

          // Abort + timeout handling
          const controller = new AbortController();
          const combinedSignal = (() => {
            if (!signal) return controller.signal;
            // If caller provided a signal, forward aborts
            if ((signal as AbortSignal).aborted) controller.abort();
            else (signal as AbortSignal).addEventListener('abort', () => controller.abort(), { once: true });
            return controller.signal;
          })();
          const timeoutMs = initTimeoutMs ?? options.timeoutMs;
          if (timeoutMs && timeoutMs > 0) {
            timeoutHandle = setTimeout(() => controller.abort(), timeoutMs);
          }

          const requestInit: RequestInit = {
            ...rest,
            method: spec.method,
            headers,
            signal: combinedSignal,
            credentials: rest.credentials ?? 'omit',
            redirect: rest.redirect ?? 'error',
            referrerPolicy: rest.referrerPolicy ?? 'no-referrer'
          };
          if (body !== undefined) {
            if (isBodyInit(body)) {
              requestInit.body = body as BodyInit;
            } else {
              if (!headers['Content-Type']) {
                headers['Content-Type'] = 'application/json';
              }
              requestInit.body = JSON.stringify(body);
            }
          }

          let response: Response;
          try {
            response = await fetchImpl(requestUrl, requestInit);
          } catch (fetchError) {
            fetchRejected = true;
            throw fetchError;
          }
          clearTimeout(timeoutHandle);
          if (!response.ok) {
            const text = await response.text().catch(() => '');
            const errorOptions = {
              status: response.status,
              url: requestUrl,
              method: spec.method,
              specId: String(id),
              bodyText: text,
              requestId: response.headers.get('x-request-id') ?? undefined
            };
            const code = startupTimeoutMs === null ? undefined : startupCode(response.status, text);
            if (code === RUNTIME_STARTUP_FAILED) {
              transition('failed');
              throw new StackemicStartupFailedError(errorOptions);
            }
            if (code === RUNTIME_NOT_READY) {
              await waitForRuntime(requestUrl, retryAfterMs(response), requestSignal, new StackemicHttpError(errorOptions));
              continue;
            }
            transition('open');
            if (shouldRetry(spec, response.status, attempt, requestHeaders)) {
              await options.interceptors?.onError?.({ id, spec, url: requestUrl, error: new Error(text), attempt });
              await sleep(backoff(attempt));
              attempt += 1;
              continue;
            }
            throw new StackemicHttpError(errorOptions);
          }
          transition('open');
          await options.interceptors?.afterResponse?.({ id, spec, url: requestUrl, response, attempt });
          const contentType = response.headers.get('content-type');
          if (spec.responseTransport === 'sse') {
            if (!contentType?.toLowerCase().includes('text/event-stream')) {
              throw new Error(
                `Streaming endpoint ${spec.id} requires a text/event-stream response`
              );
            }
            if (!response.body) {
              throw new Error(`Streaming endpoint ${spec.id} returned no response body`);
            }
            return createStackemicEventStream(response.body, controller) as StackemicEndpointResult<
              TMap,
              TId,
              TSchemas
            >;
          }
          if (response.status === 204) {
            return undefined as StackemicEndpointResult<TMap, TId, TSchemas>;
          }
          if (spec.responseTransport === 'binary') {
            return (await response.arrayBuffer()) as StackemicEndpointResult<TMap, TId, TSchemas>;
          }
          if (spec.responseTransport === 'json') {
            return (await response.json()) as StackemicEndpointResult<TMap, TId, TSchemas>;
          }
          return (await response.text()) as StackemicEndpointResult<TMap, TId, TSchemas>;
        } catch (err: unknown) {
          clearTimeout(timeoutHandle);
          // Abort handling
          if (err instanceof DOMException && (err as DOMException).name === 'AbortError') {
            const error = new StackemicAbortError();
            await options.interceptors?.onError?.({ id, spec, url: requestUrl || buildUrl(spec, base, basePath, init), error, attempt });
            throw error;
          }
          if (
            err instanceof StackemicHttpError
            || err instanceof StackemicStreamError
            || err instanceof StackemicAbortError
            || err instanceof StackemicStartupTimeoutError
          ) {
            // HTTP errors are final (unless thrown before retry check), propagate
            await options.interceptors?.onError?.({ id, spec, url: requestUrl || buildUrl(spec, base, basePath, init), error: err, attempt });
            throw err;
          }
          if (!requestUrl && err instanceof Error) {
            await options.interceptors?.onError?.({ id, spec, url: '', error: err, attempt });
            throw err;
          }
          lastError = err;
          // fetch rejects with a TypeError on a network failure; any other error is
          // not evidence that the runtime is starting.
          const notReached = fetchRejected
            && (connectionRefused(err) || (err instanceof TypeError && isRepeatable(spec, requestHeaders)));
          if (startupTimeoutMs !== null && notReached) {
            const failedUrl = requestUrl || buildUrl(spec, base, basePath, init);
            try {
              await waitForRuntime(failedUrl, null, requestSignal, err);
            } catch (waitError) {
              await options.interceptors?.onError?.({ id, spec, url: failedUrl, error: waitError, attempt });
              throw waitError;
            }
            continue;
          }
          // Network errors can be retried
          if (shouldRetry(spec, 0, attempt, requestHeaders)) {
            await options.interceptors?.onError?.({ id, spec, url: requestUrl || buildUrl(spec, base, basePath, init), error: err, attempt });
            await sleep(backoff(attempt));
            attempt += 1;
            continue;
          }
          await options.interceptors?.onError?.({ id, spec, url: requestUrl || buildUrl(spec, base, basePath, init), error: err, attempt });
          const causeMessage = err instanceof Error ? `: ${err.message}` : '';
          throw new StackemicNetworkError(`Stackemic network error${causeMessage}`, err);
        }
      }
      // Should not reach here
      throw lastError ?? new StackemicNetworkError('Stackemic request failed');
    }

    function resolve<TId extends keyof TMap>(id: TId): TMap[TId] {
      const spec = map[id];
      if (!spec) {
        throw new Error(`Unknown Stackemic endpoint: ${String(id)}`);
      }
      return spec;
    }

    function url<TId extends keyof TMap>(id: TId, init?: StackemicRequestInitFor<TMap, TId>): string {
      const spec = resolve(id);
      const value = buildUrl(spec, base, basePath, init);
      return spec.method === 'WEBSOCKET' ? websocketUrl(value) : value;
    }

    return {
      request,
      resolve,
      endpoints,
      url,
      connection
    } as StackemicClient<TMap, TSchemas>;
  };
}


export function parseRateLimit(response: Response) {
  const limit = response.headers.get('x-ratelimit-limit');
  const remaining = response.headers.get('x-ratelimit-remaining');
  const reset = response.headers.get('x-ratelimit-reset');
  const toNum = (v: string | null) => (v ? Number(v) : undefined);
  const resetSeconds = toNum(reset);
  const resetAt = typeof resetSeconds === 'number' ? new Date(Date.now() + resetSeconds * 1000) : undefined;
  return { limit: toNum(limit), remaining: toNum(remaining), resetSeconds, resetAt } as const;
}
