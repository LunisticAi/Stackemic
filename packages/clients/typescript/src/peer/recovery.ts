import type { PeerChannel, PeerMessage } from './channel.js';
import {
  CertificateExpiredError,
  errorForClose,
  PeerCallError,
  PeerRevokedError,
  PeerStreamClosedError,
  PeerStreamLimitError,
  PeerUnavailableError,
} from './errors.js';
import {
  CLOSE_ABNORMAL,
  CLOSE_EXPIRED,
  CLOSE_GOING_AWAY,
  CLOSE_IDLE,
  CLOSE_INTERNAL,
  CLOSE_NORMAL,
  CLOSE_REVOKED,
  CLOSE_SUPERSEDED,
  CLOSE_TRY_AGAIN,
} from './framing.js';
import type { LightMember } from './member.js';
import type { MemberEntry } from './store.js';

const MIN_DELAY_MS = 250;
const MAX_DELAY_MS = 15_000;
const RETRY_ATTEMPTS = 5;
/** A stream that stays open for this time was healthy: the next loss starts at the first delay. */
const STABLE_MS = 5_000;

/** The close codes after which the same stream can work again. */
const RECOVERABLE_CLOSES: ReadonlySet<number> = new Set([
  CLOSE_GOING_AWAY,
  CLOSE_ABNORMAL,
  CLOSE_INTERNAL,
  CLOSE_TRY_AGAIN,
  CLOSE_IDLE,
  CLOSE_SUPERSEDED,
]);

export interface BackoffOptions {
  /** The first delay. Each next delay is twice as long. The default is 250 ms. */
  minDelayMs?: number;
  /** The longest delay. The default is 15 s. */
  maxDelayMs?: number;
  /** A number from 0 to 1. Tests set it; the default is `Math.random`. */
  random?: () => number;
}

export interface RetryOptions extends BackoffOptions {
  /** How often the action runs at most. The default is 5. */
  attempts?: number;
  /** Which errors run the action again. The default is `isRetryable`. */
  retries?: (error: unknown) => boolean;
  /** Stop waiting: `retry` then throws the last error of the action. */
  signal?: AbortSignal;
}

/** True for an error that a later attempt can solve: the peer is away, or the stream limit is reached. */
export function isRetryable(error: unknown): boolean {
  return (
    error instanceof PeerUnavailableError ||
    error instanceof PeerStreamLimitError ||
    (error instanceof PeerStreamClosedError &&
      RECOVERABLE_CLOSES.has(error.closeCode))
  );
}

/**
 * The `recovers` rule of a stream that any full member can serve: `isRetryable`, and also a revocation
 * of the full member that served it. A revocation of this light member ends the stream.
 */
export function recoversOn(member: LightMember): (error: unknown) => boolean {
  return (error) =>
    isRetryable(error) ||
    (error instanceof PeerRevokedError && !member.isRevoked);
}

/** The wait before attempt `failures + 1`: exponential, with a random part of one half. */
export function backoffDelay(
  failures: number,
  options: BackoffOptions = {}
): number {
  const least = options.minDelayMs ?? MIN_DELAY_MS;
  const most = options.maxDelayMs ?? MAX_DELAY_MS;
  const full = Math.min(most, least * 2 ** Math.max(0, failures - 1));
  return (full * (1 + (options.random ?? Math.random)())) / 2;
}

/** Wait, and return early when the signal aborts. */
function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve();
      return;
    }
    const done = () => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', done);
      resolve();
    };
    const timer = setTimeout(done, ms);
    signal?.addEventListener('abort', done, { once: true });
  });
}

/**
 * Run `action` until it succeeds. An action that is not idempotent must not run again after
 * `PeerUnavailableError`, because the peer may have run it: pass `retries` for it.
 */
export async function retry<T>(
  action: () => Promise<T>,
  options: RetryOptions = {}
): Promise<T> {
  const attempts = options.attempts ?? RETRY_ATTEMPTS;
  const retries = options.retries ?? isRetryable;
  for (let failures = 1; ; failures += 1) {
    try {
      return await action();
    } catch (error) {
      if (failures >= attempts || !retries(error) || options.signal?.aborted) {
        throw error;
      }
      await pause(backoffDelay(failures, options), options.signal);
      if (options.signal?.aborted) {
        throw error;
      }
    }
  }
}

export interface FullMemberOptions {
  /** Which full members can serve the action, for example by `permissions`. The default is all. */
  accepts?: (entry: MemberEntry) => boolean;
}

/**
 * Run `action` on one full member, and on the next one when a member is away. Members with an open
 * session come first, so calls stay on one member while it answers. When every known member is away,
 * it reads the member list again and tries the new ones. A member whose open session ended while the
 * action ran gets the action once more, on a new session.
 *
 * Use it for reads, and for actions that may run twice: a member can go away after it ran the action.
 * Data that one node owns needs that node: call it by its node ID.
 */
export async function withFullMember<T>(
  member: LightMember,
  action: (nodeId: string) => Promise<T>,
  options: FullMemberOptions = {}
): Promise<T> {
  const tried = new Set<string>();
  const lost = new Set<string>();
  let last: unknown = new PeerUnavailableError(
    'no full member can serve this action'
  );
  const tryAll = async (): Promise<{ value: T } | null> => {
    for (const nodeId of candidates(member, options.accepts)) {
      if (tried.has(nodeId)) {
        continue;
      }
      tried.add(nodeId);
      const connected = member.openSessions.includes(nodeId);
      try {
        return { value: await action(nodeId) };
      } catch (error) {
        // A revoked full member is out of the list; a revoked light member can go nowhere.
        const gone =
          error instanceof PeerUnavailableError ||
          (error instanceof PeerRevokedError && !member.isRevoked);
        if (!gone) {
          throw error;
        }
        last = error;
        if (connected && !member.openSessions.includes(nodeId)) {
          lost.add(nodeId);
        }
      }
    }
    return null;
  };
  const first = await tryAll();
  if (first !== null) {
    return first.value;
  }
  try {
    await member.refreshMembers();
  } catch (error) {
    if (!(error instanceof PeerUnavailableError)) {
      throw error;
    }
    if (lost.size === 0) {
      throw last;
    }
  }
  for (const nodeId of lost) {
    tried.delete(nodeId);
  }
  const second = await tryAll();
  if (second !== null) {
    return second.value;
  }
  throw last;
}

function candidates(
  member: LightMember,
  accepts: (entry: MemberEntry) => boolean = () => true
): string[] {
  const open = new Set(member.openSessions);
  const rank = (entry: MemberEntry) =>
    open.has(entry.nodeId) ? 0 : entry.state === 'connected' ? 1 : 2;
  return member.members
    .filter(accepts)
    .sort((left, right) => rank(left) - rank(right))
    .map((entry) => entry.nodeId);
}

/**
 * `connecting`: a channel opens. `open`: messages flow. `waiting`: the stream is lost and opens
 * again after a delay. `ended`: it does not open again.
 */
export type StreamState = 'connecting' | 'open' | 'waiting' | 'ended';

/** Why a stream ended. `error` is null after a normal close. */
export interface StreamEnd {
  code: number;
  reason: string;
  error: Error | null;
}

export interface RecoveringStreamOptions extends BackoffOptions {
  /**
   * Open the channel. It runs again after each loss, so it can choose another member, and it can put
   * the position that the last channel reached into the payload.
   */
  open: () => Promise<PeerChannel>;
  /** Send the first frames of each new channel. The state is `open` when it resolves. */
  start?: (channel: PeerChannel) => Promise<void> | void;
  /** Take the next message. The stream reads on when it resolves. An error ends the stream. */
  message: (
    message: Exclude<PeerMessage, { type: 'close' }>
  ) => Promise<void> | void;
  /** The state changed. */
  state?: (state: StreamState) => void;
  /** Whether to open the stream again after `error`. The default is `isRetryable`. */
  recovers?: (error: unknown) => boolean;
}

/** The error that the close code of a stream means, or null for a normal close. */
function streamError(code: number, reason: string): PeerCallError | null {
  switch (code) {
    case CLOSE_NORMAL:
      return null;
    case CLOSE_REVOKED:
    case CLOSE_EXPIRED:
      return errorForClose(code, reason);
    default:
      return new PeerStreamClosedError(code, reason);
  }
}

/**
 * A route stream that opens again after a lost connection. It ends after a normal close, a refusal, a
 * revoked or expired member, and `close()`.
 *
 * It does not send lost messages again: the application knows which of them are safe to repeat.
 */
export class RecoveringStream {
  /** Resolves once, when the stream does not open again. It never rejects. */
  readonly ended: Promise<StreamEnd>;
  private current: PeerChannel | null = null;
  private status: StreamState = 'connecting';
  private wakeUp: AbortController | null = null;
  private stopped: StreamEnd | null = null;
  private restarting = false;
  private interrupt: () => void = () => undefined;
  private stop: (end: StreamEnd) => void = () => undefined;
  private readonly stopping = new Promise<StreamEnd>((resolve) => {
    this.stop = resolve;
  });

  constructor(private readonly options: RecoveringStreamOptions) {
    this.ended = this.run().then((end) => {
      this.current = null;
      this.become('ended');
      return end;
    });
  }

  /** The open channel, or null while the stream is lost. */
  get channel(): PeerChannel | null {
    return this.status === 'open' ? this.current : null;
  }

  get state(): StreamState {
    return this.status;
  }

  /** Open the stream now instead of after the delay: the app is visible, or the network is back. */
  wake(): void {
    this.wakeUp?.abort();
  }

  /**
   * Drop the channel and open a new one now. Use it when the channel can be dead without a close,
   * for example after a phone slept, or when `open` reaches a new light member.
   */
  restart(): void {
    if (this.stopped !== null) {
      return;
    }
    this.restarting = true;
    this.interrupt();
    this.wake();
  }

  /** End the stream. It does not open again. */
  async close(code = CLOSE_NORMAL, reason = ''): Promise<void> {
    this.stopped ??= { code, reason, error: null };
    // A peer that does not answer the close frame must not hold the stream.
    this.stop(this.stopped);
    this.wake();
    await this.current?.close(code, reason);
    await this.ended;
  }

  private become(state: StreamState): void {
    if (this.status === state) {
      return;
    }
    this.status = state;
    try {
      this.options.state?.(state);
    } catch {
      // A listener must not break the stream.
    }
  }

  private async run(): Promise<StreamEnd> {
    // The constructor returns first, so that a listener can use the stream.
    await Promise.resolve();
    const recovers = this.options.recovers ?? isRetryable;
    let failures = 0;
    while (this.stopped === null) {
      this.become('connecting');
      this.restarting = false;
      const interrupted = new Promise<null>((resolve) => {
        this.interrupt = () => resolve(null);
      });
      let end: StreamEnd;
      let openedAt: number | null = null;
      try {
        const opening = this.options.open();
        const channel = await Promise.race([
          opening,
          this.stopping.then(() => null),
          interrupted,
        ]);
        if (channel === null) {
          // The channel that still opens has no reader: end it when it comes.
          void opening.then(
            (late) => late.close(CLOSE_NORMAL, 'ended'),
            () => undefined
          );
          continue;
        }
        this.current = channel;
        await this.options.start?.(channel);
        openedAt = Date.now();
        this.become('open');
        const read = await Promise.race([
          this.read(channel),
          this.stopping,
          interrupted,
        ]);
        end = read ?? {
          code: CLOSE_GOING_AWAY,
          reason: 'restart',
          error: new PeerStreamClosedError(CLOSE_GOING_AWAY, 'restart'),
        };
      } catch (error) {
        end = {
          code:
            error instanceof PeerStreamClosedError
              ? error.closeCode
              : CLOSE_ABNORMAL,
          reason: error instanceof Error ? error.message : String(error),
          error: error instanceof Error ? error : new Error(String(error)),
        };
      }
      const channel = this.current;
      this.current = null;
      if (this.stopped !== null) {
        break;
      }
      if (this.restarting) {
        failures = 0;
        void channel?.abort();
        continue;
      }
      if (end.error === null || !recovers(end.error)) {
        await channel?.close(CLOSE_NORMAL, 'ended');
        return end;
      }
      await channel?.abort();
      if (openedAt !== null && Date.now() - openedAt >= STABLE_MS) {
        failures = 0;
      }
      failures += 1;
      this.become('waiting');
      if (this.stopped !== null || this.restarting) {
        continue;
      }
      this.wakeUp = new AbortController();
      await pause(backoffDelay(failures, this.options), this.wakeUp.signal);
      this.wakeUp = null;
    }
    return this.stopped as StreamEnd;
  }

  private async read(channel: PeerChannel): Promise<StreamEnd> {
    for (;;) {
      const message = await channel.receive();
      if (message.type === 'close') {
        const { code, reason } = message;
        return { code, reason, error: streamError(code, reason) };
      }
      if (this.current !== channel) {
        // The stream left this channel while the message came: its reader is gone.
        return { code: CLOSE_GOING_AWAY, reason: 'left', error: null };
      }
      await this.options.message(message);
    }
  }
}

/** True for an error that no later attempt of this member can solve: it must join again. */
export function endsMembership(error: unknown): boolean {
  return (
    error instanceof PeerRevokedError ||
    error instanceof CertificateExpiredError
  );
}
