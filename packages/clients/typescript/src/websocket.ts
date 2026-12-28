import { Validator } from '@cfworker/json-schema';

export const STACKEMIC_WEBSOCKET_PROTOCOL = 'stackemic.json.v1';
export type StackemicConnectionState =
  | 'connecting'
  | 'open'
  | 'reconnecting'
  | 'closed'
  | 'failed';

export interface StackemicSubscription {
  readonly state: StackemicConnectionState;
  dispose(): void;
}

export interface StackemicReconnectOptions {
  /** Retries per interruption; readiness resets the budget. */
  attempts?: number;
  delayMs?: number;
  maxDelayMs?: number;
}

export interface StackemicSubscriptionOptions<TMessage> {
  signal?: AbortSignal;
  /** Deadline for connection, authentication, and subscription readiness. */
  timeoutMs?: number;
  reconnect?: false | StackemicReconnectOptions;
  onMessage?: (message: TMessage) => void;
  onReady?: (event: { reconnected: boolean }) => void;
  onStateChange?: (state: StackemicConnectionState) => void;
  onError?: (error: StackemicWebSocketError) => void;
}

export interface StackemicWebSocketOptions {
  /** Called for every connection attempt, including reconnects. */
  getToken?: () => string | undefined | Promise<string | undefined>;
  reconnect?: false | StackemicReconnectOptions;
  timeoutMs?: number;
  createSocket?: (url: string, protocols: string[]) => WebSocket;
}

export type StackemicWebSocketMethod<TInput, TMessage> = {
  (
    ...args: {} extends TInput
      ? [input?: TInput, options?: StackemicSubscriptionOptions<TMessage>]
      : [input: TInput, options?: StackemicSubscriptionOptions<TMessage>]
  ): StackemicSubscription;
  url(...args: {} extends TInput ? [input?: TInput] : [input: TInput]): string;
};

export class StackemicWebSocketError extends Error {
  constructor(
    message: string,
    readonly code:
      | 'connection'
      | 'protocol'
      | 'message'
      | 'callback'
      | 'timeout'
      | 'authentication',
    readonly closeCode?: number,
    /** RFC 6901 pointer to the message value that failed validation. */
    readonly pointer?: string,
    /** Close reason; a mapped server error sends its error code. */
    readonly closeReason?: string
  ) {
    super(message);
    this.name = 'StackemicWebSocketError';
  }
}

export function websocketUrl(value: string): string {
  const url = new URL(value, globalThis.location?.href);
  if (url.protocol === 'https:') url.protocol = 'wss:';
  else if (url.protocol === 'http:') url.protocol = 'ws:';
  else if (url.protocol !== 'wss:' && url.protocol !== 'ws:') {
    throw new Error('WebSocket endpoint requires an HTTP(S) or WS(S) URL');
  }
  if (url.username || url.password || url.hash)
    throw new Error('Invalid WebSocket endpoint URL');
  return url.href;
}

const schemaKeywords = [
  'allOf',
  'anyOf',
  'oneOf',
  'prefixItems',
  'items',
  'additionalItems',
  'contains',
  'not',
  'if',
  'then',
  'else',
  'additionalProperties',
  'unevaluatedItems',
  'unevaluatedProperties',
  'propertyNames',
];
const schemaMapKeywords = [
  'properties',
  'patternProperties',
  'dependentSchemas',
  '$defs',
  'definitions',
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function mapSchemas(
  schemas: Readonly<Record<string, unknown>>
): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(schemas).map(([key, value]) => [
      key,
      withoutFormatAssertions(value),
    ])
  );
}

// JSON Schema 2020-12 treats format as an annotation. The server already
// validated each message, and it sends naive datetimes without an offset.
function withoutFormatAssertions(schema: unknown): unknown {
  if (!isRecord(schema)) return schema;
  const { format: _format, ...result } = schema;
  for (const key of schemaKeywords) {
    const value = result[key];
    if (Array.isArray(value)) result[key] = value.map(withoutFormatAssertions);
    else if (value !== undefined) result[key] = withoutFormatAssertions(value);
  }
  for (const key of schemaMapKeywords) {
    if (isRecord(result[key])) result[key] = mapSchemas(result[key]);
  }
  return result;
}

function positive(value: number, name: string, zero = false): number {
  if (!Number.isFinite(value) || value < (zero ? 0 : 1)) {
    throw new Error(`Invalid WebSocket ${name}`);
  }
  return value;
}

/** Internal transport implementation used by generated stack methods. */
export function createWebSocketSubscription<TMessage>(
  url: string,
  schema: unknown,
  schemas: Readonly<Record<string, unknown>>,
  defaults: StackemicWebSocketOptions = {},
  options: StackemicSubscriptionOptions<TMessage> = {}
): StackemicSubscription {
  const reconnect = options.reconnect ?? defaults.reconnect;
  const config = reconnect === false ? {} : reconnect;
  const attempts = positive(config?.attempts ?? 5, 'reconnect attempts', true);
  if (!Number.isInteger(attempts))
    throw new Error('WebSocket reconnect attempts must be an integer');
  const delay = positive(config?.delayMs ?? 250, 'reconnect delay');
  const maxDelay = positive(
    config?.maxDelayMs ?? 10_000,
    'maximum reconnect delay'
  );
  const timeout = positive(
    options.timeoutMs ?? defaults.timeoutMs ?? 10_000,
    'timeout'
  );
  const validator = new Validator(
    {
      ...(withoutFormatAssertions(isRecord(schema) ? schema : {}) as object),
      components: { schemas: mapSchemas(schemas) },
    },
    '2020-12'
  );
  let state: StackemicConnectionState = 'connecting';
  let terminal = false;
  let generation = 0;
  let retries = 0;
  let wasReady = false;
  let socket: WebSocket | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let deadline: ReturnType<typeof setTimeout> | undefined;
  let detach: (() => void) | undefined;

  const report = (error: StackemicWebSocketError) => {
    try {
      options.onError?.(error);
    } catch {
      /* User error handlers cannot break cleanup. */
    }
  };
  const invoke = (callback: (() => void) | undefined) => {
    try {
      callback?.();
    } catch {
      report(
        new StackemicWebSocketError('WebSocket callback failed', 'callback')
      );
    }
  };
  const transition = (next: StackemicConnectionState) => {
    state = next;
    invoke(() => options.onStateChange?.(next));
  };
  const clean = () => {
    generation += 1;
    clearTimeout(timer);
    clearTimeout(deadline);
    timer = undefined;
    deadline = undefined;
    detach?.();
    detach = undefined;
    const previous = socket;
    socket = undefined;
    if (previous && previous.readyState < 2)
      previous.close(1000, 'Subscription disposed');
  };
  const finish = (next: 'closed' | 'failed') => {
    if (terminal) return;
    terminal = true;
    clean();
    options.signal?.removeEventListener('abort', dispose);
    transition(next);
  };
  const dispose = () => finish('closed');
  const subscription: StackemicSubscription = {
    get state() {
      return state;
    },
    dispose,
  };
  const fail = (error: StackemicWebSocketError, recoverable: boolean) => {
    if (terminal) return;
    clean();
    report(error);
    if (terminal) return;
    if (!recoverable || reconnect === false || retries >= attempts) {
      finish('failed');
      return;
    }
    const wait =
      Math.min(maxDelay, delay * 2 ** retries++) * (0.8 + Math.random() * 0.2);
    transition('reconnecting');
    if (!terminal)
      timer = setTimeout(() => {
        void connect();
      }, wait);
  };
  const connect = async () => {
    if (terminal) return;
    const current = ++generation;
    const active = () => !terminal && generation === current;
    deadline = setTimeout(() => {
      if (active())
        fail(
          new StackemicWebSocketError(
            'WebSocket readiness timed out',
            'timeout'
          ),
          true
        );
    }, timeout);
    let token: string | undefined;
    try {
      token = await defaults.getToken?.();
      if (!active()) return;
      if (
        token !== undefined &&
        (typeof token !== 'string' ||
          !token ||
          new TextEncoder().encode(token).length > 16_384 ||
          /\s/.test(token))
      ) {
        throw new Error('Invalid bearer token');
      }
    } catch {
      if (active())
        fail(
          new StackemicWebSocketError(
            'WebSocket authentication failed',
            'authentication'
          ),
          false
        );
      return;
    }
    try {
      const currentSocket = defaults.createSocket
        ? defaults.createSocket(url, [STACKEMIC_WEBSOCKET_PROTOCOL])
        : new WebSocket(url, [STACKEMIC_WEBSOCKET_PROTOCOL]);
      socket = currentSocket;
      let ready = false;
      const onOpen = () => {
        if (!active()) return;
        if (currentSocket.protocol !== STACKEMIC_WEBSOCKET_PROTOCOL) {
          fail(
            new StackemicWebSocketError(
              'Server did not negotiate Stackemic WebSocket protocol',
              'protocol'
            ),
            false
          );
          return;
        }
        try {
          currentSocket.send(
            JSON.stringify({ type: 'authenticate', token: token ?? null })
          );
        } catch {
          fail(
            new StackemicWebSocketError(
              'WebSocket authentication send failed',
              'connection'
            ),
            true
          );
          return;
        }
        token = undefined;
        transition('open');
      };
      const onMessage = (event: MessageEvent) => {
        if (!active()) return;
        let frame: any;
        let pointer: string | undefined;
        try {
          if (typeof event.data !== 'string') throw new Error();
          frame = JSON.parse(event.data);
          if (!frame || typeof frame !== 'object' || Array.isArray(frame))
            throw new Error();
          if (
            frame.type === 'ready' &&
            Object.keys(frame).length === 1 &&
            !ready
          ) {
            ready = true;
            retries = 0;
            clearTimeout(deadline);
            const reconnected = wasReady;
            wasReady = true;
            invoke(() => options.onReady?.({ reconnected }));
            return;
          }
          if (
            frame.type !== 'message' ||
            Object.keys(frame).length !== 2 ||
            !('data' in frame)
          )
            throw new Error();
          const result = validator.validate(frame.data);
          if (!result.valid) {
            pointer = result.errors
              .map((error) => error.instanceLocation.slice(1))
              .reduce((deepest, location) =>
                location.length > deepest.length ? location : deepest
              );
            throw new Error();
          }
        } catch {
          fail(
            new StackemicWebSocketError(
              pointer === undefined
                ? 'Invalid WebSocket message'
                : `Invalid WebSocket message at ${JSON.stringify(pointer)}`,
              'message',
              undefined,
              pointer
            ),
            false
          );
          return;
        }
        invoke(() => options.onMessage?.(frame.data as TMessage));
      };
      const onClose = (event: CloseEvent) => {
        if (!active()) return;
        if (event.code === 1000) {
          finish('closed');
          return;
        }
        fail(
          new StackemicWebSocketError(
            'WebSocket connection closed',
            'connection',
            event.code,
            undefined,
            event.reason || undefined
          ),
          [1001, 1006, 1011, 1012, 1013].includes(event.code)
        );
      };
      // Browsers deliver close after error; only close schedules retries.
      const onError = () => {};
      currentSocket.addEventListener('open', onOpen);
      currentSocket.addEventListener('message', onMessage);
      currentSocket.addEventListener('close', onClose);
      currentSocket.addEventListener('error', onError);
      detach = () => {
        currentSocket.removeEventListener('open', onOpen);
        currentSocket.removeEventListener('message', onMessage);
        currentSocket.removeEventListener('close', onClose);
        currentSocket.removeEventListener('error', onError);
      };
    } catch {
      if (active())
        fail(
          new StackemicWebSocketError(
            'WebSocket connection failed',
            'connection'
          ),
          true
        );
    }
  };
  if (options.signal?.aborted) dispose();
  else {
    options.signal?.addEventListener('abort', dispose, { once: true });
    // Permit callers to store the handle before any user callback can run.
    timer = setTimeout(() => {
      if (!terminal) {
        transition('connecting');
        void connect();
      }
    }, 0);
  }
  return subscription;
}
