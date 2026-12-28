import { concat, utf8 } from './bytes.js';
import { canonicalJson } from './canonical.js';
import { errorForCode, ProtocolError } from './errors.js';
import { decodeHead, encodeFrame, encodeHead, FRAME_BYTES } from './framing.js';

export const PEER_ALPN = utf8('stackemic/peer/2');
export const JOIN_ALPN = utf8('stackemic/join/2');
/** The envelope (head and answer) format. It never changes: a new format needs a new ALPN. */
export const ENVELOPE_VERSION = 2;
/** The message protocol versions that this client speaks. */
export const PEER_PROTOCOLS: readonly number[] = [10];
export const HELLO_TIMEOUT_MS = 5000;
export const JOIN_TIMEOUT_MS = 15000;
export const RPC_TIMEOUT_MS = 30000;
export const IDLE_SESSION_MS = 60000;
export const DEFAULT_MAX_MESSAGE_BYTES = 1 << 20;
const MAX_ID_LENGTH = 64;

export function newId(): string {
  if (typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) =>
    byte.toString(16).padStart(2, '0')
  ).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export interface EncodedRequest {
  id: string;
  data: Uint8Array;
}

/** A request: one head frame and one body frame. */
export function encodeRequest(
  op: string,
  body: Record<string, unknown>,
  options: { maxBytes?: number; id?: string } = {}
): EncodedRequest {
  const id = options.id ?? newId();
  const payload = canonicalJson(body);
  if (payload.length > (options.maxBytes ?? DEFAULT_MAX_MESSAGE_BYTES)) {
    throw new ProtocolError('message exceeds the size limit');
  }
  const head = encodeHead({ v: ENVELOPE_VERSION, kind: 'request', op, id });
  return { id, data: concat(head, encodeFrame(FRAME_BYTES, payload)) };
}

function raiseOrBody(value: Record<string, unknown>, expectedId: string): void {
  if (value.v !== ENVELOPE_VERSION || value.id !== expectedId) {
    throw new ProtocolError('answer does not match the request');
  }
  if (value.ok === true) {
    return;
  }
  const error = value.error;
  if (value.ok !== false || typeof error !== 'object' || error === null) {
    throw new ProtocolError('answer is malformed');
  }
  const record = error as Record<string, unknown>;
  const status = record.status;
  throw errorForCode(
    String(record.code ?? 'internal_error'),
    String(record.message ?? ''),
    typeof status === 'number' && Number.isInteger(status) ? status : 500
  );
}

function parseObject(
  payload: Uint8Array,
  label: string
): Record<string, unknown> {
  let value: unknown;
  try {
    value = JSON.parse(
      new TextDecoder('utf-8', { fatal: true }).decode(payload)
    );
  } catch {
    throw new ProtocolError(`${label} is not valid JSON`);
  }
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ProtocolError(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

/** The body of an answer (the payload of its `BYTES` frame). An error answer throws its error class. */
export function decodeAnswer(
  payload: Uint8Array,
  expectedId: string
): Record<string, unknown> {
  const value = parseObject(payload, 'response');
  raiseOrBody(value, expectedId);
  const body = value.body;
  if (typeof body !== 'object' || body === null || Array.isArray(body)) {
    throw new ProtocolError('response is malformed');
  }
  return body as Record<string, unknown>;
}

export type StreamKind = 'stream' | 'service';

/** The head that opens a stream: a route stream, or a service stream. */
export function encodeStreamOpen(
  kind: StreamKind,
  target: Record<string, unknown>,
  options: { id?: string } = {}
): EncodedRequest {
  const id = options.id ?? newId();
  return { id, data: encodeHead({ v: ENVELOPE_VERSION, kind, id, ...target }) };
}

/** Check the answer head of a stream (the payload of its `HEAD` frame). A refusal throws its error class. */
export function checkStreamAnswer(payload: Uint8Array, streamId: string): void {
  raiseOrBody(decodeHead(payload), streamId);
}

/** The highest protocol version that both sides speak, or `null`. */
export function choosePeerProtocol(theirs: readonly number[]): number | null {
  const common = theirs.filter((version) => PEER_PROTOCOLS.includes(version));
  return common.length > 0 ? Math.max(...common) : null;
}

export { MAX_ID_LENGTH };
