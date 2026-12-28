/**
 * Push helpers for light members: receiver keys, decryption of an RFC 8291 record (aes128gcm),
 * the plaintext envelope, and the types of the relay contract. WebCrypto only.
 */

const subtle = (): SubtleCrypto => {
  const value = globalThis.crypto?.subtle;
  if (!value) throw new Error('WebCrypto is not available');
  return value;
};

const encoder = new TextEncoder();
const decoder = new TextDecoder();

const KEY_ID_LENGTH = 65;
const HEADER_LENGTH = 16 + 4 + 1 + KEY_ID_LENGTH;
const TAG_AND_DELIMITER = 17;

export interface PushKeys {
  /** The uncompressed P-256 point, base64url (65 bytes). Send it as `p256dh`. */
  p256dh: string;
  /** 16 random bytes, base64url. Send it as `auth`. */
  auth: string;
  /** The receiver private key. The app stores it (it is extractable). */
  privateKey: CryptoKey;
}

export interface PushEnvelope {
  v: 1;
  kind: 'notify' | 'clear';
  tag: string;
  data: unknown;
  data_b64: string | null;
}

export type PushPlatform = 'apns' | 'fcm' | 'webpush';

/** The body of `POST <relay>/v1/push`. */
export interface PushRelayRequest {
  platform: PushPlatform;
  endpoint: string;
  /** The base64url record, or the `{"v": 1, "c": record}` value that the platform carries. */
  record: string;
  kind: 'notify' | 'clear';
  collapse_key: string;
  ttl_seconds: number;
  priority: 'normal' | 'high';
  topic: string | null;
}

/** The JSON body of a refusal: 410 answers `gone`, 400 answers `invalid`. */
export type PushRelayAnswer = { reason: 'gone' } | { reason: 'invalid'; detail: string };

export function toBase64Url(bytes: Uint8Array): string {
  let text = '';
  for (const byte of bytes) text += String.fromCharCode(byte);
  return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function fromBase64Url(text: string): Uint8Array {
  const padded = text.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (text.length % 4)) % 4);
  const raw = atob(padded);
  const bytes = new Uint8Array(raw.length);
  for (let index = 0; index < raw.length; index += 1) bytes[index] = raw.charCodeAt(index);
  return bytes;
}

/** Generate a receiver key pair and auth secret for a registration. */
export async function generatePushKeys(): Promise<PushKeys> {
  const pair = await subtle().generateKey({ name: 'ECDH', namedCurve: 'P-256' }, true, ['deriveBits']);
  const raw = new Uint8Array(await subtle().exportKey('raw', pair.publicKey));
  const auth = globalThis.crypto.getRandomValues(new Uint8Array(16));
  return { p256dh: toBase64Url(raw), auth: toBase64Url(auth), privateKey: pair.privateKey };
}

async function hkdf(secret: Uint8Array, salt: Uint8Array, info: Uint8Array, length: number): Promise<Uint8Array> {
  const key = await subtle().importKey('raw', secret as BufferSource, 'HKDF', false, ['deriveBits']);
  const bits = await subtle().deriveBits(
    { name: 'HKDF', hash: 'SHA-256', salt: salt as BufferSource, info: info as BufferSource },
    key,
    length * 8,
  );
  return new Uint8Array(bits);
}

function concat(...parts: Uint8Array[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((total, part) => total + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

/** Decrypt one aes128gcm record. Throws `Error` when the record is short, forged or malformed. */
export async function decryptPushRecord(
  record: Uint8Array | string,
  keys: { privateKey: CryptoKey; auth: string },
): Promise<Uint8Array> {
  const bytes = typeof record === 'string' ? fromBase64Url(record) : record;
  if (bytes.length < HEADER_LENGTH + TAG_AND_DELIMITER) throw new Error('record is too short');
  const salt = bytes.slice(0, 16);
  if (bytes[20] !== KEY_ID_LENGTH) throw new Error('record key identifier is not a P-256 point');
  const sender = bytes.slice(21, 21 + KEY_ID_LENGTH);
  const ciphertext = bytes.slice(HEADER_LENGTH);
  const jwk = await subtle().exportKey('jwk', keys.privateKey);
  if (!jwk.x || !jwk.y) throw new Error('private key is not a P-256 key');
  const receiver = concat(Uint8Array.of(4), fromBase64Url(jwk.x), fromBase64Url(jwk.y));
  let senderKey: CryptoKey;
  try {
    senderKey = await subtle().importKey('raw', sender as BufferSource, { name: 'ECDH', namedCurve: 'P-256' }, false, []);
  } catch {
    throw new Error('record sender key is not valid');
  }
  const shared = new Uint8Array(
    await subtle().deriveBits({ name: 'ECDH', public: senderKey }, keys.privateKey, 256),
  );
  const ikm = await hkdf(shared, fromBase64Url(keys.auth), concat(encoder.encode('WebPush: info\0'), receiver, sender), 32);
  const cek = await hkdf(ikm, salt, encoder.encode('Content-Encoding: aes128gcm\0'), 16);
  const nonce = await hkdf(ikm, salt, encoder.encode('Content-Encoding: nonce\0'), 12);
  const aes = await subtle().importKey('raw', cek as BufferSource, 'AES-GCM', false, ['decrypt']);
  let padded: Uint8Array;
  try {
    padded = new Uint8Array(await subtle().decrypt({ name: 'AES-GCM', iv: nonce as BufferSource }, aes, ciphertext as BufferSource));
  } catch {
    throw new Error('record authentication failed');
  }
  let end = padded.length;
  while (end > 0 && padded[end - 1] === 0) end -= 1;
  if (end === 0 || padded[end - 1] !== 2) throw new Error('record has no final delimiter');
  return padded.slice(0, end - 1);
}

/** Parse the plaintext of a push message. Throws on another version or kind. */
export function parsePushEnvelope(plaintext: Uint8Array): PushEnvelope {
  const value = JSON.parse(decoder.decode(plaintext)) as Partial<PushEnvelope> | null;
  if (!value || typeof value !== 'object') throw new Error('push envelope is not an object');
  if (value.v !== 1) throw new Error('push envelope has an unknown version');
  if (value.kind !== 'notify' && value.kind !== 'clear') throw new Error('push envelope has an unknown kind');
  if (typeof value.tag !== 'string') throw new Error('push envelope has no tag');
  return {
    v: 1,
    kind: value.kind,
    tag: value.tag,
    data: value.data ?? null,
    data_b64: value.data_b64 ?? null,
  };
}
