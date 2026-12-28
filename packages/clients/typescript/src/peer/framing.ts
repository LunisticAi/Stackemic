import { fromUtf8, utf8 } from './bytes.js';
import { canonicalJson } from './canonical.js';
import { ProtocolError } from './errors.js';

export const FRAME_HEAD = 0;
export const FRAME_TEXT = 1;
export const FRAME_BYTES = 2;
export const FRAME_CLOSE = 3;
export const FRAME_PREFIX_SIZE = 5;
export const MAX_HEAD_BYTES = 16 * 1024;
export const MAX_CLOSE_BYTES = 1024;
export const MAX_CLOSE_REASON_BYTES = 123;

export const CLOSE_NORMAL = 1000;
export const CLOSE_GOING_AWAY = 1001;
export const CLOSE_PROTOCOL = 1002;
export const CLOSE_ABNORMAL = 1006;
export const CLOSE_POLICY = 1008;
export const CLOSE_TOO_BIG = 1009;
export const CLOSE_INTERNAL = 1011;
export const CLOSE_TRY_AGAIN = 1013;
export const CLOSE_IDLE = 4000;
export const CLOSE_REVOKED = 4001;
export const CLOSE_SUPERSEDED = 4002;
export const CLOSE_EXPIRED = 4003;

export interface Frame {
  readonly kind: number;
  readonly payload: Uint8Array;
}

/** What a frame reader needs of a stream. `read` gives `null` at the end of the stream. */
export interface ByteSource {
  read(limit: number): Promise<Uint8Array | null>;
  readExact(size: number): Promise<Uint8Array>;
}

const KINDS = new Set([FRAME_HEAD, FRAME_TEXT, FRAME_BYTES, FRAME_CLOSE]);

export function encodeFrame(kind: number, payload: Uint8Array): Uint8Array {
  if (!KINDS.has(kind)) {
    throw new ProtocolError(`unknown frame kind: ${kind}`);
  }
  const out = new Uint8Array(FRAME_PREFIX_SIZE + payload.length);
  new DataView(out.buffer).setUint8(0, kind);
  new DataView(out.buffer).setUint32(1, payload.length, false);
  out.set(payload, FRAME_PREFIX_SIZE);
  return out;
}

export function encodeHead(head: Record<string, unknown>): Uint8Array {
  const payload = canonicalJson(head);
  if (payload.length > MAX_HEAD_BYTES) {
    throw new ProtocolError('frame head exceeds the size limit');
  }
  return encodeFrame(FRAME_HEAD, payload);
}

export function decodeHead(payload: Uint8Array): Record<string, unknown> {
  let value: unknown;
  try {
    value = JSON.parse(fromUtf8(payload));
  } catch {
    throw new ProtocolError('frame head is not valid JSON');
  }
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ProtocolError('frame head must be an object');
  }
  return value as Record<string, unknown>;
}

/** Cut `text` to `maxBytes` of UTF-8 without splitting a character. */
function cutUtf8(text: string, maxBytes: number): string {
  let out = '';
  let size = 0;
  for (const char of text) {
    const length = utf8(char).length;
    if (size + length > maxBytes) {
      break;
    }
    out += char;
    size += length;
  }
  return out;
}

export function encodeCloseFrame(code: number, reason: string): Uint8Array {
  const text = cutUtf8(reason, MAX_CLOSE_REASON_BYTES);
  return encodeFrame(FRAME_CLOSE, canonicalJson({ code, reason: text }));
}

export function decodeCloseFrame(payload: Uint8Array): {
  code: number;
  reason: string;
} {
  let value: unknown;
  try {
    value = JSON.parse(fromUtf8(payload));
  } catch {
    throw new ProtocolError('close frame is not valid JSON');
  }
  const record = (
    typeof value === 'object' && value !== null ? value : {}
  ) as Record<string, unknown>;
  const { code, reason } = record;
  if (
    typeof code !== 'number' ||
    !Number.isInteger(code) ||
    typeof reason !== 'string'
  ) {
    throw new ProtocolError('close frame is malformed');
  }
  return { code, reason };
}

/** The text of a connection close: `"<code> <reason>"`, cut to the close limit. */
export function closeText(code: number, reason: string): string {
  return cutUtf8(`${code} ${reason}`, MAX_CLOSE_REASON_BYTES);
}

/** The code and the reason of a close text, or `null` when the text has no code. */
export function parseCloseText(
  text: string
): { code: number; reason: string } | null {
  const space = text.indexOf(' ');
  const code = space === -1 ? text : text.slice(0, space);
  if (!/^[0-9]{4}$/.test(code)) {
    return null;
  }
  return {
    code: Number(code),
    reason: space === -1 ? '' : text.slice(space + 1),
  };
}

function limitFor(kind: number, maxBytes: number): number {
  switch (kind) {
    case FRAME_HEAD:
      return MAX_HEAD_BYTES;
    case FRAME_CLOSE:
      return MAX_CLOSE_BYTES;
    case FRAME_TEXT:
    case FRAME_BYTES:
      return maxBytes;
    default:
      throw new ProtocolError(`unknown frame kind: ${kind}`);
  }
}

/** Reads frames from a byte source, one at a time. */
export class FrameReader {
  constructor(private readonly source: ByteSource) {}

  /** The next frame, or `null` when the stream ends cleanly before a frame starts. */
  async next(maxBytes: number): Promise<Frame | null> {
    const prefix = new Uint8Array(FRAME_PREFIX_SIZE);
    let have = 0;
    while (have < FRAME_PREFIX_SIZE) {
      const chunk = await this.source.read(FRAME_PREFIX_SIZE - have);
      if (chunk === null || chunk.length === 0) {
        if (have === 0) {
          return null;
        }
        throw new ProtocolError('stream ended inside a frame');
      }
      prefix.set(chunk, have);
      have += chunk.length;
    }
    const view = new DataView(prefix.buffer);
    const kind = view.getUint8(0);
    const length = view.getUint32(1, false);
    if (length > limitFor(kind, maxBytes)) {
      throw new ProtocolError('frame exceeds the size limit');
    }
    const payload =
      length > 0 ? await this.source.readExact(length) : new Uint8Array(0);
    return { kind, payload };
  }
}
