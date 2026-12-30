import { fromUtf8, utf8 } from './bytes.js';
import { PeerStreamClosedError, PeerUnavailableError } from './errors.js';
import {
  CLOSE_ABNORMAL,
  CLOSE_GOING_AWAY,
  CLOSE_INTERNAL,
  CLOSE_NORMAL,
  CLOSE_PROTOCOL,
  decodeCloseFrame,
  encodeCloseFrame,
  encodeFrame,
  FRAME_BYTES,
  FRAME_CLOSE,
  FRAME_TEXT,
  FrameReader,
} from './framing.js';
import type { PeerStream } from './transport.js';

export type PeerMessage =
  | { type: 'text'; data: string }
  | { type: 'bytes'; data: Uint8Array }
  | { type: 'close'; code: number; reason: string };

/** The WebSocket close code that a refusal status means (the inverse of the Python table). */
export function closeCodeForRefusal(status: number): number {
  switch (status) {
    case 403:
      return 1008;
    case 404:
      return 4004;
    case 503:
      return 1013;
    default:
      return CLOSE_INTERNAL;
  }
}

/**
 * End both directions of a stream that nobody reads any more. It does not wait: a transport that
 * hangs, or that holds a lock for a pending read, must not hold the caller.
 */
export function abandon(stream: PeerStream, code = CLOSE_GOING_AWAY): void {
  void stream.reset(code).catch(() => undefined);
  void stream.stop(code).catch(() => undefined);
}

export interface ChannelOptions {
  maxBytes: number;
  onClose?: (channel: PeerChannel) => void;
}

/** One open route stream or WebSocket route: text, bytes, and a close code with a reason. */
export class PeerChannel {
  private readonly reader: FrameReader | null;
  private sentClose = false;
  private sendQueue: Promise<void> = Promise.resolve();
  private ended: { code: number; reason: string } | null = null;
  private wakeReader: () => void = () => undefined;

  constructor(
    private readonly stream: PeerStream | null,
    private readonly options: ChannelOptions
  ) {
    this.reader = stream === null ? null : new FrameReader(stream);
  }

  /** A channel that a peer refused: it holds only its close. */
  static refused(
    code: number,
    reason: string,
    options: ChannelOptions
  ): PeerChannel {
    const channel = new PeerChannel(null, options);
    channel.end(code, reason);
    return channel;
  }

  get closed(): boolean {
    return this.ended !== null;
  }

  get closeCode(): number | null {
    return this.ended?.code ?? null;
  }

  get closeReason(): string | null {
    return this.ended?.reason ?? null;
  }

  private closeMessage(): PeerMessage {
    const { code, reason } = this.ended as unknown as {
      code: number;
      reason: string;
    };
    return { type: 'close', code, reason };
  }

  private end(code: number, reason: string): { code: number; reason: string } {
    if (this.ended === null) {
      this.ended = { code, reason };
      this.options.onClose?.(this);
    }
    return this.ended;
  }

  private async sendFrame(kind: number, payload: Uint8Array): Promise<void> {
    if (this.ended !== null || this.sentClose || this.stream === null) {
      const info = this.ended;
      throw new PeerStreamClosedError(
        info?.code ?? CLOSE_NORMAL,
        info?.reason ?? 'closed'
      );
    }
    if (payload.length > this.options.maxBytes) {
      throw new RangeError(
        `a peer stream message may have at most ${this.options.maxBytes} bytes`
      );
    }
    const stream = this.stream;
    const run = this.sendQueue.then(() =>
      stream.send(encodeFrame(kind, payload))
    );
    this.sendQueue = run.catch(() => undefined);
    await run;
  }

  sendText(text: string): Promise<void> {
    return this.sendFrame(FRAME_TEXT, utf8(text));
  }

  sendBytes(data: Uint8Array): Promise<void> {
    return this.sendFrame(FRAME_BYTES, data.slice());
  }

  /** The next message. After the close it gives the `close` message again. */
  async receive(): Promise<PeerMessage> {
    if (this.ended !== null || this.reader === null) {
      return this.closeMessage();
    }
    let frame;
    try {
      const lost = new Promise<'lost'>((resolve) => {
        this.wakeReader = () => resolve('lost');
      });
      const next = await Promise.race([
        this.reader.next(this.options.maxBytes),
        lost,
      ]);
      if (next === 'lost') {
        return this.closeMessage();
      }
      frame = next;
    } catch (error) {
      if (this.ended !== null) {
        return this.closeMessage();
      }
      if (error instanceof PeerStreamClosedError) {
        return { type: 'close', ...this.end(error.closeCode, error.reason) };
      }
      if (error instanceof PeerUnavailableError) {
        return { type: 'close', ...this.end(CLOSE_ABNORMAL, error.message) };
      }
      await this.abort(CLOSE_PROTOCOL);
      return this.closeMessage();
    }
    if (frame === null) {
      return {
        type: 'close',
        ...this.end(CLOSE_ABNORMAL, 'stream ended without a close frame'),
      };
    }
    if (frame.kind === FRAME_TEXT) {
      try {
        return { type: 'text', data: fromUtf8(frame.payload) };
      } catch {
        await this.close(CLOSE_PROTOCOL, 'invalid UTF-8');
        return this.closeMessage();
      }
    }
    if (frame.kind === FRAME_BYTES) {
      return { type: 'bytes', data: frame.payload };
    }
    if (frame.kind === FRAME_CLOSE) {
      const { code, reason } = decodeCloseFrame(frame.payload);
      if (!this.sentClose) {
        await this.finishWith(code, reason);
      }
      return { type: 'close', ...this.end(code, reason) };
    }
    await this.abort(CLOSE_INTERNAL);
    return this.closeMessage();
  }

  private async finishWith(code: number, reason: string): Promise<void> {
    this.sentClose = true;
    const stream = this.stream;
    if (stream === null) {
      return;
    }
    try {
      await this.sendQueue;
      await stream.send(encodeCloseFrame(code, reason));
      await stream.finish();
    } catch {
      // The peer already ended the stream.
    }
  }

  /** Send a close frame, finish the stream, and end the channel. */
  async close(code = CLOSE_NORMAL, reason = ''): Promise<void> {
    if (this.ended !== null || this.sentClose) {
      return;
    }
    await this.finishWith(code, reason);
    this.end(code, reason);
  }

  /** End the channel because its session is gone. A read that waits gives the close message. */
  lose(reason: string): void {
    this.end(CLOSE_ABNORMAL, reason);
    this.wakeReader();
  }

  /** End both directions at once. A `receive` that waits gives the close message. */
  async abort(code = CLOSE_GOING_AWAY): Promise<void> {
    if (this.ended !== null) {
      return;
    }
    this.end(code, 'aborted');
    this.wakeReader();
    if (this.stream !== null) {
      abandon(this.stream, code);
    }
  }

  async *[Symbol.asyncIterator](): AsyncGenerator<PeerMessage, void, void> {
    for (;;) {
      const message = await this.receive();
      yield message;
      if (message.type === 'close') {
        return;
      }
    }
  }
}
