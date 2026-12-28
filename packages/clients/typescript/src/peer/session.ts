import { verifyCertificate, parseCertificate } from './certificate.js';
import { closeCodeForRefusal, PeerChannel } from './channel.js';
import {
  errorForClose,
  PeerCallError,
  PeerUnavailableError,
  ProtocolError,
  PeerUnauthorizedError,
} from './errors.js';
import {
  CLOSE_GOING_AWAY,
  CLOSE_PROTOCOL,
  FRAME_BYTES,
  FRAME_HEAD,
  FrameReader,
  MAX_HEAD_BYTES,
} from './framing.js';
import {
  checkStreamAnswer,
  choosePeerProtocol,
  decodeAnswer,
  DEFAULT_MAX_MESSAGE_BYTES,
  encodeRequest,
  encodeStreamOpen,
  HELLO_TIMEOUT_MS,
  PEER_ALPN,
  PEER_PROTOCOLS,
  RPC_TIMEOUT_MS,
} from './protocol.js';
import type { MemberState } from './store.js';
import {
  addressToWire,
  type PeerAddress,
  type PeerConnection,
  type PeerEndpoint,
  type PeerStream,
} from './transport.js';

export interface SessionOptions {
  /** The time that the hello may take. */
  timeoutMs?: number;
  /** The time that one request may take. */
  rpcTimeoutMs?: number;
  maxBytes?: number;
  now?: () => number;
  /** The display labels of the hello. */
  labels?: readonly string[];
}

/** The longest wait for the answer that shows that a session still works. */
const PROBE_TIMEOUT_MS = 5_000;

async function within<T>(
  promise: Promise<T>,
  timeoutMs: number,
  message: string,
  onTimeout: () => void
): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      onTimeout();
      reject(new PeerUnavailableError(message));
    }, timeoutMs);
  });
  try {
    return await Promise.race([promise, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * End both directions of a stream that nobody reads any more. It does not wait: a transport that
 * hangs must not hold the caller.
 */
function abandon(stream: PeerStream): void {
  void stream.reset(CLOSE_GOING_AWAY).catch(() => undefined);
  void stream.stop(CLOSE_GOING_AWAY).catch(() => undefined);
}

/** One hello-checked call session with a full member. */
export class PeerSession {
  lastUsedAt: number;
  /** Open streams hold the session: it is not idle while a stream is open. */
  holds = 0;
  /** Resolves when the connection ends, with the error that its close code means. */
  readonly closed: Promise<PeerCallError>;
  private closeInfo: { code: number; reason: string } | null = null;
  private endLocally: (info: { code: number; reason: string }) => void = () =>
    undefined;
  /** What still waits on this session: each entry ends its request or its channel. */
  private readonly waiting = new Set<(error: PeerCallError) => void>();
  private probing: Promise<void> | null = null;

  constructor(
    readonly nodeId: string,
    readonly connection: PeerConnection,
    public certificateExpiresAtMs: number,
    private readonly options: Required<
      Pick<SessionOptions, 'now' | 'rpcTimeoutMs' | 'maxBytes'>
    >
  ) {
    this.lastUsedAt = options.now();
    const dropped = new Promise<{ code: number; reason: string }>((resolve) => {
      this.endLocally = resolve;
    });
    this.closed = Promise.race([connection.closed(), dropped]).then((info) => {
      this.closeInfo ??= info;
      return errorForClose(this.closeInfo.code, this.closeInfo.reason);
    });
  }

  /**
   * Leave a session that does not answer. The session, its requests, and its channels end at once,
   * also when the transport never reports the end of the connection.
   */
  drop(reason: string): void {
    if (this.closeInfo !== null) {
      return;
    }
    const info = { code: CLOSE_GOING_AWAY, reason };
    this.closeInfo = info;
    this.endLocally(info);
    const error = errorForClose(info.code, info.reason);
    for (const end of [...this.waiting]) {
      end(error);
    }
    void this.connection.close(info.code, reason).catch(() => undefined);
  }

  /** The code and the reason of the close, once the connection ended. */
  get closeDetails(): { code: number; reason: string } | null {
    return this.closeInfo;
  }

  get isClosed(): boolean {
    return this.closeInfo !== null;
  }

  /** The error that a failed call means: the close of the connection, when there is one. */
  private async explain(error: unknown): Promise<unknown> {
    if (error instanceof PeerCallError && error.code !== 'peer_unavailable') {
      return error;
    }
    const settled = await Promise.race([
      this.closed,
      new Promise<null>((resolve) => setTimeout(() => resolve(null), 25)),
    ]);
    return settled ?? error;
  }

  /**
   * Run `use` on a new stream, within a time limit. A time-out ends the stream, also a stream that
   * the connection opens after it.
   */
  private async onStream<T>(
    use: (stream: PeerStream) => Promise<T>,
    limit: { timeoutMs: number; message: string; onTimeout?: () => void }
  ): Promise<T> {
    let stream: PeerStream | null = null;
    let expired = false;
    let end: (error: PeerCallError) => void = () => undefined;
    const ended = new Promise<never>((_resolve, reject) => {
      end = reject;
    });
    const run = async (): Promise<T> => {
      const opened = await this.connection.openStream();
      if (expired) {
        abandon(opened);
        throw new PeerUnavailableError(limit.message);
      }
      stream = opened;
      return use(opened);
    };
    this.waiting.add(end);
    try {
      return await within(
        Promise.race([run(), ended]),
        limit.timeoutMs,
        limit.message,
        () => {
          expired = true;
          if (stream !== null) {
            abandon(stream);
          }
          limit.onTimeout?.();
        }
      );
    } finally {
      this.waiting.delete(end);
    }
  }

  /** Run a call on a new stream. After a time-out, find out whether the session still works. */
  private async guarded<T>(
    use: (stream: PeerStream) => Promise<T>,
    message: string
  ): Promise<T> {
    let timedOut = false;
    this.lastUsedAt = this.options.now();
    try {
      return await this.onStream(use, {
        timeoutMs: this.options.rpcTimeoutMs,
        message,
        onTimeout: () => {
          timedOut = true;
        },
      });
    } catch (error) {
      const meaning = await this.explain(error);
      if (timedOut) {
        await this.probe();
      }
      throw meaning;
    } finally {
      this.lastUsedAt = this.options.now();
    }
  }

  /**
   * Ask for a small answer, and drop the session when none comes. One slow route must not end the
   * other calls and streams of a session that works. Calls that time out together share one probe.
   */
  private probe(): Promise<void> {
    this.probing ??= this.runProbe().finally(() => {
      this.probing = null;
    });
    return this.probing;
  }

  private async runProbe(): Promise<void> {
    if (this.isClosed) {
      return;
    }
    const op = 'network.members';
    const { id, data } = encodeRequest(
      op,
      {},
      { maxBytes: this.options.maxBytes }
    );
    try {
      await this.onStream((stream) => this.exchange(stream, id, data), {
        timeoutMs: Math.min(PROBE_TIMEOUT_MS, this.options.rpcTimeoutMs),
        message: `peer did not answer ${op} in time`,
      });
    } catch (error) {
      // A refusal is an answer: the session works.
      if (
        !(error instanceof PeerCallError) ||
        error instanceof PeerUnavailableError
      ) {
        this.drop('the peer does not answer');
      }
    }
  }

  private async exchange(
    stream: PeerStream,
    id: string,
    data: Uint8Array
  ): Promise<Record<string, unknown>> {
    await stream.send(data);
    await stream.finish();
    const frame = await new FrameReader(stream).next(this.options.maxBytes);
    if (frame === null || frame.kind !== FRAME_BYTES) {
      throw new ProtocolError('response is malformed');
    }
    return decodeAnswer(frame.payload, id);
  }

  /** Send one request and return the body of its answer. */
  async request(
    op: string,
    body: Record<string, unknown> = {}
  ): Promise<Record<string, unknown>> {
    const { id, data } = encodeRequest(op, body, {
      maxBytes: this.options.maxBytes,
    });
    return this.guarded(
      (stream) => this.exchange(stream, id, data),
      `peer did not answer ${op} in time`
    );
  }

  /** Open a route stream or a WebSocket route. */
  async openRouteStream(
    route: string,
    payload: Record<string, unknown> = {}
  ): Promise<PeerChannel> {
    const { id, data } = encodeStreamOpen('stream', { route, payload });
    return this.guarded(async (stream) => {
      await stream.send(data);
      const frame = await new FrameReader(stream).next(MAX_HEAD_BYTES);
      if (frame === null || frame.kind !== FRAME_HEAD) {
        throw new ProtocolError('stream answer is malformed');
      }
      try {
        checkStreamAnswer(frame.payload, id);
      } catch (error) {
        if (
          error instanceof PeerCallError &&
          error.code === 'websocket_refused'
        ) {
          return PeerChannel.refused(
            closeCodeForRefusal(error.status),
            error.message,
            { maxBytes: this.options.maxBytes }
          );
        }
        throw error;
      }
      return this.hold(stream);
    }, `peer did not open ${route} in time`);
  }

  /** A channel that holds the session until it ends. */
  private hold(stream: PeerStream): PeerChannel {
    const lose = (error: PeerCallError) => channel.lose(error.message);
    const channel = new PeerChannel(stream, {
      maxBytes: this.options.maxBytes,
      onClose: () => {
        this.holds -= 1;
        this.waiting.delete(lose);
        this.lastUsedAt = this.options.now();
      },
    });
    this.holds += 1;
    this.waiting.add(lose);
    return channel;
  }

  async close(code: number, reason: string): Promise<void> {
    await this.connection.close(code, reason);
  }
}

function helloBody(
  endpoint: PeerEndpoint,
  state: MemberState,
  labels: readonly string[]
): Record<string, unknown> {
  return {
    purpose: 'call',
    member: 'light',
    certificate: state.certificate,
    application: state.application,
    address: addressToWire(endpoint.address()),
    labels: [...labels],
    protocols: [...PEER_PROTOCOLS],
    stackemic_version: null,
    application_version: null,
    replication_digest: null,
  };
}

function checkAnswer(
  answer: Record<string, unknown>,
  connection: PeerConnection,
  state: MemberState,
  nowMs: number
): number {
  if (answer.member === 'light') {
    throw new PeerUnauthorizedError('the peer is not a full member');
  }
  const certificate = parseCertificate(String(answer.certificate ?? ''));
  verifyCertificate(certificate, {
    network: state.networkId,
    nowMs,
    revoked: state.revoked,
  });
  if (certificate.node !== connection.remoteNodeId) {
    throw new PeerUnauthorizedError(
      'certificate does not belong to the connected node'
    );
  }
  if (
    typeof answer.application !== 'string' ||
    answer.application !== certificate.application
  ) {
    throw new PeerUnauthorizedError(
      'hello application does not match the certificate'
    );
  }
  const address = answer.address as { node_id?: unknown } | undefined;
  if (
    address !== undefined &&
    address !== null &&
    address.node_id !== certificate.node
  ) {
    throw new PeerUnauthorizedError(
      'hello address does not belong to the certificate node'
    );
  }
  const protocols = Array.isArray(answer.protocols)
    ? (answer.protocols as number[])
    : [];
  const version = choosePeerProtocol(
    protocols.filter((item) => Number.isInteger(item))
  );
  if (version === null) {
    throw new ProtocolError('protocol incompatible');
  }
  return certificate.expiresAtMs;
}

/**
 * Dial a full member, send the light hello, and check the answer: the certificate (signature,
 * network, expiry, revocation list), the node ID, the application, and protocol 10. A failure
 * closes the connection with `CLOSE_PROTOCOL` and throws.
 */
export async function openSession(
  endpoint: PeerEndpoint,
  address: PeerAddress,
  state: MemberState,
  options: SessionOptions = {}
): Promise<PeerSession> {
  const now = options.now ?? Date.now;
  const settings = {
    now,
    rpcTimeoutMs: options.rpcTimeoutMs ?? RPC_TIMEOUT_MS,
    maxBytes: options.maxBytes ?? DEFAULT_MAX_MESSAGE_BYTES,
  };
  let dialed: PeerConnection | null = null;
  let expired = false;
  const refuse = (connection: PeerConnection): Promise<void> =>
    connection.close(CLOSE_PROTOCOL, 'hello failed').catch(() => undefined);
  const hello = async (): Promise<PeerSession> => {
    const connection = await endpoint.connect(address, PEER_ALPN);
    dialed = connection;
    try {
      if (expired) {
        throw new PeerUnavailableError('peer did not answer the hello in time');
      }
      const session = new PeerSession(
        connection.remoteNodeId,
        connection,
        0,
        settings
      );
      const answer = await session.request(
        'network.hello',
        helloBody(endpoint, state, options.labels ?? [])
      );
      session.certificateExpiresAtMs = checkAnswer(
        answer,
        connection,
        state,
        now()
      );
      return session;
    } catch (error) {
      await refuse(connection);
      throw error;
    }
  };
  return within(
    hello(),
    options.timeoutMs ?? HELLO_TIMEOUT_MS,
    'peer did not answer the hello in time',
    () => {
      expired = true;
      if (dialed !== null) {
        void refuse(dialed);
      }
    }
  );
}
