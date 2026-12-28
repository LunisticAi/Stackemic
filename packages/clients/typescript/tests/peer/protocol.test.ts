import { describe, expect, it } from 'vitest';

import { concat, toBase64, utf8 } from '../../src/peer/bytes.js';
import {
  CertificateSupersededError,
  PeerCallError,
  PeerRevokedError,
  PeerUnauthorizedError,
  PeerUnavailableError,
  ProtocolError,
} from '../../src/peer/errors.js';
import {
  encodeFrame,
  FRAME_BYTES,
  FRAME_PREFIX_SIZE,
} from '../../src/peer/framing.js';
import * as protocol from '../../src/peer/protocol.js';
import { bytesOf, vectors } from './vectors.js';

const payloadOf = (frame: Uint8Array) => frame.subarray(FRAME_PREFIX_SIZE);

describe('constants', () => {
  it('match the shared vectors', () => {
    const constants = vectors.constants;
    expect(new TextDecoder().decode(protocol.PEER_ALPN)).toBe(
      constants.peer_alpn
    );
    expect(new TextDecoder().decode(protocol.JOIN_ALPN)).toBe(
      constants.join_alpn
    );
    expect(protocol.ENVELOPE_VERSION).toBe(constants.envelope_version);
    expect(protocol.PEER_PROTOCOLS).toEqual(constants.peer_protocols);
    expect(protocol.HELLO_TIMEOUT_MS).toBe(
      constants.hello_timeout_seconds * 1000
    );
    expect(protocol.JOIN_TIMEOUT_MS).toBe(
      constants.join_timeout_seconds * 1000
    );
  });
});

describe('requests', () => {
  for (const vector of vectors.requests) {
    it(`${vector.op} is the same bytes as Python`, () => {
      const request = protocol.encodeRequest(vector.op, vector.body, {
        id: vector.id,
      });
      expect(request.id).toBe(vector.id);
      expect(request.data).toEqual(bytesOf(vector.data));
    });
  }

  it('refuses a body over the limit and makes a random ID', () => {
    expect(() =>
      protocol.encodeRequest('x', { big: 'y'.repeat(100) }, { maxBytes: 10 })
    ).toThrow(/size limit/);
    const first = protocol.encodeRequest('x', {});
    const second = protocol.encodeRequest('x', {});
    expect(first.id).not.toBe(second.id);
    expect(first.id).toMatch(/^[0-9a-f-]{36}$/);
  });
});

describe('answers', () => {
  it('reads an ok answer', () => {
    const ok = vectors.answers.ok;
    expect(protocol.decodeAnswer(payloadOf(bytesOf(ok.data)), ok.id)).toEqual(
      ok.body
    );
  });

  it('throws the class of each error code', () => {
    const classes: Record<string, new (...args: never[]) => PeerCallError> = {
      peer_revoked: PeerRevokedError,
      certificate_superseded: CertificateSupersededError,
      peer_unauthorized: PeerUnauthorizedError,
      peer_unavailable: PeerUnavailableError,
      protocol_invalid: ProtocolError,
    };
    for (const error of vectors.answers.errors) {
      let thrown: unknown;
      try {
        protocol.decodeAnswer(payloadOf(bytesOf(error.data)), error.id);
      } catch (caught) {
        thrown = caught;
      }
      expect(thrown).toBeInstanceOf(classes[error.code]);
      expect((thrown as PeerCallError).code).toBe(error.code);
      expect((thrown as PeerCallError).status).toBe(error.status);
      expect((thrown as PeerCallError).message).toBe(error.message);
    }
  });

  it('refuses an answer for another request or another shape', () => {
    const ok = vectors.answers.ok;
    expect(() =>
      protocol.decodeAnswer(payloadOf(bytesOf(ok.data)), 'other')
    ).toThrow(/does not match/);
    expect(() => protocol.decodeAnswer(utf8('[]'), ok.id)).toThrow(/object/);
    expect(() => protocol.decodeAnswer(utf8('nope'), ok.id)).toThrow(/JSON/);
    const noBody = utf8(JSON.stringify({ v: 2, id: ok.id, ok: true }));
    expect(() => protocol.decodeAnswer(noBody, ok.id)).toThrow(/malformed/);
    const odd = utf8(
      JSON.stringify({
        v: 2,
        id: ok.id,
        ok: false,
        error: { code: 'x_y', message: 'm' },
      })
    );
    try {
      protocol.decodeAnswer(odd, ok.id);
    } catch (error) {
      expect((error as PeerCallError).code).toBe('x_y');
      expect((error as PeerCallError).status).toBe(500);
    }
  });
});

describe('stream heads', () => {
  it('opens like Python', () => {
    const open = vectors.stream_heads.open;
    const encoded = protocol.encodeStreamOpen(
      'stream',
      { route: 'route-id', payload: {} },
      { id: open.id }
    );
    expect(encoded.data).toEqual(bytesOf(open.head));
    const service = vectors.stream_heads.service;
    expect(
      protocol.encodeStreamOpen(
        'service',
        { service: 'any' },
        { id: service.id }
      ).data
    ).toEqual(bytesOf(service.head));
  });

  it('checks an accept and a refusal', () => {
    const { accept, refusal } = vectors.stream_heads;
    protocol.checkStreamAnswer(payloadOf(bytesOf(accept.head)), accept.id);
    expect(() =>
      protocol.checkStreamAnswer(payloadOf(bytesOf(refusal.head)), refusal.id)
    ).toThrow(PeerUnauthorizedError);
    expect(() =>
      protocol.checkStreamAnswer(payloadOf(bytesOf(accept.head)), 'other')
    ).toThrow(ProtocolError);
  });
});

describe('protocol choice', () => {
  it('chooses the highest common version', () => {
    expect(protocol.choosePeerProtocol([9, 10, 11])).toBe(10);
    expect(protocol.choosePeerProtocol([9])).toBeNull();
    expect(protocol.choosePeerProtocol([])).toBeNull();
  });

  it('keeps the helper frames stable', () => {
    const frame = encodeFrame(FRAME_BYTES, utf8('{}'));
    expect(toBase64(concat(frame))).toBe(toBase64(frame));
  });
});
