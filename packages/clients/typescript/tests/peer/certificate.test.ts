import { describe, expect, it } from 'vitest';

import { canonicalJson } from '../../src/peer/canonical.js';
import {
  certificateToJson,
  parseCertificate,
  signedBytes,
  verifyCertificate,
} from '../../src/peer/certificate.js';
import { toBase64, utf8 } from '../../src/peer/bytes.js';
import {
  CertificateExpiredError,
  MembershipError,
  PeerRevokedError,
  ProtocolError,
} from '../../src/peer/errors.js';
import { decodeTicket, relaysOf } from '../../src/peer/ticket.js';
import { bytesOf, vectors } from './vectors.js';

const certificates = vectors.certificates;

describe('valid certificates', () => {
  for (const [index, vector] of certificates.valid.entries()) {
    it(`certificate ${index} is read, rebuilt and verified like Python`, () => {
      const certificate = parseCertificate(vector.json);
      expect(certificate.issuedAtMs).toBe(vector.issued_at_ms);
      expect(certificate.expiresAtMs).toBe(vector.expires_at_ms);
      expect(signedBytes(certificate)).toEqual(bytesOf(vector.canonical));
      expect(certificateToJson(certificate)).toBe(
        JSON.stringify(JSON.parse(vector.json))
      );
      verifyCertificate(certificate, {
        network: certificates.network,
        nowMs: vector.now_ms,
      });
    });

    it(`certificate ${index} fails after expiry, in the future and when revoked`, () => {
      const certificate = parseCertificate(vector.json);
      const network = certificates.network;
      expect(() =>
        verifyCertificate(certificate, { network, nowMs: vector.expires_at_ms })
      ).toThrow(CertificateExpiredError);
      expect(() =>
        verifyCertificate(certificate, {
          network,
          nowMs: vector.issued_at_ms - 400_000,
        })
      ).toThrow(/future/);
      verifyCertificate(certificate, {
        network,
        nowMs: vector.issued_at_ms - 299_000,
      });
      expect(() =>
        verifyCertificate(certificate, {
          network,
          nowMs: vector.now_ms,
          revoked: [certificate.node],
        })
      ).toThrow(PeerRevokedError);
      verifyCertificate(certificate, {
        network,
        nowMs: vector.now_ms,
        revoked: ['other'],
      });
    });
  }
});

describe('invalid certificates', () => {
  for (const vector of certificates.invalid) {
    it(vector.name, () => {
      if (vector.reason === 'parse') {
        expect(() => parseCertificate(vector.json)).toThrow(ProtocolError);
        return;
      }
      const certificate = parseCertificate(vector.json);
      expect(() =>
        verifyCertificate(certificate, {
          network: vector.network,
          nowMs: certificates.valid[0].now_ms,
        })
      ).toThrow(MembershipError);
    });
  }

  it('names version 4 when it reads another version', () => {
    const text = JSON.stringify({
      body: { ...JSON.parse(certificates.valid[0].json).body, v: 3 },
      signature: '',
    });
    expect(() => parseCertificate(text)).toThrow(
      /version ${CERTIFICATE_VERSION}/.source.length ? /version 4/ : /x/
    );
  });

  it('refuses text that is not a certificate', () => {
    for (const text of [
      '',
      '[]',
      '{"body": 1}',
      '{"body": {}, "signature": "!!"}',
      'not json',
    ]) {
      expect(() => parseCertificate(text)).toThrow(ProtocolError);
    }
  });

  it('refuses a boolean or negative timestamp', () => {
    const base = JSON.parse(certificates.valid[0].json);
    for (const value of [true, -1, 1.5, '5']) {
      const text = JSON.stringify({
        ...base,
        body: { ...base.body, expires_at_ms: value },
      });
      expect(() => parseCertificate(text)).toThrow(/malformed/);
    }
  });
});

describe('canonical JSON', () => {
  it('refuses a number that is not a safe integer', () => {
    expect(() => canonicalJson({ a: 1.5 })).toThrow(ProtocolError);
    expect(() => canonicalJson({ a: Number.MAX_SAFE_INTEGER + 1 })).toThrow(
      ProtocolError
    );
    expect(() => canonicalJson({ a: undefined })).not.toThrow();
    expect(
      new TextDecoder().decode(
        canonicalJson({ b: [1, null], a: { z: true, y: false } })
      )
    ).toBe('{"a":{"y":false,"z":true},"b":[1,null]}');
  });

  it('sorts keys by code point, not by UTF-16 unit', () => {
    const astral = String.fromCodePoint(0x1f600);
    const bmp = String.fromCodePoint(0xff5e);
    const text = new TextDecoder().decode(
      canonicalJson({ [astral]: 1, [bmp]: 2 })
    );
    expect(text.indexOf('ff5e')).toBeLessThan(text.indexOf('d83d'));
  });
});

describe('tickets', () => {
  for (const vector of vectors.tickets) {
    it('decodes like Python', () => {
      const ticket = decodeTicket(vector.ticket);
      expect(ticket.network).toBe(vector.network);
      expect(ticket.admin.nodeId).toBe(vector.admin.node_id);
      expect(ticket.admin.relayUrl).toBe(vector.admin.relay_url);
      expect(ticket.admin.directAddresses).toEqual(
        vector.admin.direct_addresses
      );
      expect(toBase64(ticket.secret)).toBe(vector.secret);
    });
  }

  const ticketWith = (relayUrl: string | null) => ({
    network: 'a'.repeat(64),
    admin: { nodeId: 'b'.repeat(64), relayUrl, directAddresses: [] },
    secret: new Uint8Array(32),
  });

  it('gives the https relay of a ticket to a browser', () => {
    expect(relaysOf(ticketWith('https://relay.example/'))).toEqual([
      'https://relay.example/',
    ]);
  });

  it('refuses a ticket without a relay or with an http relay', () => {
    expect(() => relaysOf(ticketWith(null))).toThrow(ProtocolError);
    expect(() => relaysOf(ticketWith('http://127.0.0.1:3340'))).toThrow(
      /Iroh\(relays=/
    );
  });

  it('gives an http relay only with allowInsecure', () => {
    expect(
      relaysOf(ticketWith('http://127.0.0.1:3340'), { allowInsecure: true })
    ).toEqual(['http://127.0.0.1:3340']);
  });

  it('refuses other text', () => {
    for (const text of ['', 'stkn2.AAAA', 'stkn1.!!!', 'stkn1.e30']) {
      expect(() => decodeTicket(text)).toThrow(ProtocolError);
    }
    expect(() => decodeTicket('stkn1.' + toBase64(utf8('{}')))).toThrow(
      /malformed/
    );
  });
});
