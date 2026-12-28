import { ed25519 } from '@noble/curves/ed25519.js';

import { toHex } from './bytes.js';

/** The node ID of a secret key: the Ed25519 public key as lowercase hexadecimal text. */
export function nodeIdOf(secretKey: Uint8Array): string {
  return toHex(ed25519.getPublicKey(secretKey));
}

/** A new 32-byte secret key. */
export function newSecretKey(): Uint8Array {
  return crypto.getRandomValues(new Uint8Array(32));
}
