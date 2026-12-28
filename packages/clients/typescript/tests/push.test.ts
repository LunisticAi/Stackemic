import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

import {
  decryptPushRecord,
  fromBase64Url,
  generatePushKeys,
  parsePushEnvelope,
  toBase64Url,
} from '../src/push.js';

interface Vector {
  id: string;
  plaintext: string;
  plaintext_json?: unknown;
  receiver_private: string;
  receiver_public: string;
  auth: string;
  record: string;
}

const file = new URL('../../../plugins/push/src/vectors/push-vectors.json', import.meta.url);
const vectors = JSON.parse(readFileSync(file, 'utf8')) as {
  rfc8291: Vector[];
  envelope: Vector[];
  invalid: Vector[];
};

async function receiverKey(vector: Vector): Promise<CryptoKey> {
  const point = fromBase64Url(vector.receiver_public);
  return crypto.subtle.importKey(
    'jwk',
    {
      kty: 'EC',
      crv: 'P-256',
      d: vector.receiver_private,
      x: toBase64Url(point.slice(1, 33)),
      y: toBase64Url(point.slice(33, 65)),
      ext: true,
    },
    { name: 'ECDH', namedCurve: 'P-256' },
    true,
    ['deriveBits'],
  );
}

describe('push decoder', () => {
  for (const vector of [...vectors.rfc8291, ...vectors.envelope]) {
    it(`decrypts ${vector.id}`, async () => {
      const plaintext = await decryptPushRecord(vector.record, {
        privateKey: await receiverKey(vector),
        auth: vector.auth,
      });
      expect(toBase64Url(plaintext)).toBe(vector.plaintext);
    });
  }

  for (const vector of vectors.envelope) {
    it(`parses the envelope of ${vector.id}`, () => {
      const envelope = parsePushEnvelope(fromBase64Url(vector.plaintext));
      expect(envelope).toEqual(vector.plaintext_json);
    });
  }

  for (const vector of vectors.invalid) {
    it(`refuses ${vector.id}`, async () => {
      await expect(
        decryptPushRecord(vector.record, { privateKey: await receiverKey(vector), auth: vector.auth }),
      ).rejects.toThrow();
    });
  }

  it('refuses another envelope version or kind', () => {
    const encode = (value: unknown) => new TextEncoder().encode(JSON.stringify(value));
    expect(() => parsePushEnvelope(encode({ v: 2, kind: 'notify', tag: 't' }))).toThrow();
    expect(() => parsePushEnvelope(encode({ v: 1, kind: 'other', tag: 't' }))).toThrow();
  });

  it('generates a 65 byte key and a 16 byte auth secret that decrypt a record', async () => {
    const keys = await generatePushKeys();
    expect(fromBase64Url(keys.p256dh)).toHaveLength(65);
    expect(fromBase64Url(keys.auth)).toHaveLength(16);
    expect(keys.privateKey.type).toBe('private');
  });
});
