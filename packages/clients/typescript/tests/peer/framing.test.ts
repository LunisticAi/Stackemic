import { describe, expect, it } from 'vitest';

import * as framing from '../../src/peer/framing.js';
import { canonicalJson } from '../../src/peer/canonical.js';
import { ProtocolError } from '../../src/peer/errors.js';
import { concat, fromUtf8, utf8 } from '../../src/peer/bytes.js';
import { bytesOf, chunkedSource, vectors } from './vectors.js';

describe('constants', () => {
  it('match the shared vectors', () => {
    const constants = vectors.constants;
    expect(framing.MAX_HEAD_BYTES).toBe(constants.max_head_bytes);
    expect(framing.MAX_CLOSE_BYTES).toBe(constants.max_close_bytes);
    expect(framing.MAX_CLOSE_REASON_BYTES).toBe(
      constants.max_close_reason_bytes
    );
    expect([
      framing.FRAME_HEAD,
      framing.FRAME_TEXT,
      framing.FRAME_BYTES,
      framing.FRAME_CLOSE,
    ]).toEqual([
      constants.frame_kinds.head,
      constants.frame_kinds.text,
      constants.frame_kinds.bytes,
      constants.frame_kinds.close,
    ]);
    const codes = framing as unknown as Record<string, number>;
    for (const [name, value] of Object.entries(constants.close_codes)) {
      expect(codes[name]).toBe(value);
    }
  });
});

describe('frames', () => {
  for (const vector of vectors.frames) {
    it(`encode and read ${vector.name}`, async () => {
      const frame = bytesOf(vector.frame);
      expect(framing.encodeFrame(vector.kind, bytesOf(vector.payload))).toEqual(
        frame
      );
      for (const chunk of [1, 3, 1000]) {
        const reader = new framing.FrameReader(chunkedSource(frame, chunk));
        const read = await reader.next(1 << 20);
        expect(read?.kind).toBe(vector.kind);
        expect(read?.payload).toEqual(bytesOf(vector.payload));
        expect(await reader.next(1 << 20)).toBeNull();
      }
    });
  }

  it('reads several frames in a row', async () => {
    const all = concat(
      ...vectors.frames.map((vector: { frame: string }) =>
        bytesOf(vector.frame)
      )
    );
    const reader = new framing.FrameReader(chunkedSource(all, 7));
    let count = 0;
    while ((await reader.next(1 << 20)) !== null) {
      count += 1;
    }
    expect(count).toBe(vectors.frames.length);
  });

  it('refuses a cut frame, an unknown kind and a large payload', async () => {
    const frame = framing.encodeFrame(framing.FRAME_BYTES, new Uint8Array(10));
    await expect(
      new framing.FrameReader(chunkedSource(frame.subarray(0, 3), 8)).next(100)
    ).rejects.toBeInstanceOf(ProtocolError);
    const unknown = new Uint8Array([9, 0, 0, 0, 0]);
    await expect(
      new framing.FrameReader(chunkedSource(unknown, 8)).next(100)
    ).rejects.toThrow(/unknown frame kind/);
    await expect(
      new framing.FrameReader(chunkedSource(frame, 8)).next(5)
    ).rejects.toThrow(/size limit/);
    const head = new Uint8Array([0, 0, 0, 0x40, 0x01]);
    await expect(
      new framing.FrameReader(chunkedSource(head, 8)).next(1 << 20)
    ).rejects.toThrow(/size limit/);
    const close = new Uint8Array([3, 0, 0, 0x04, 0x01]);
    await expect(
      new framing.FrameReader(chunkedSource(close, 8)).next(1 << 20)
    ).rejects.toThrow(/size limit/);
    expect(() => framing.encodeFrame(7, new Uint8Array(0))).toThrow(
      ProtocolError
    );
  });
});

describe('heads', () => {
  for (const [index, vector] of vectors.heads.entries()) {
    it(`encode head ${index} like Python`, () => {
      expect(canonicalJson(vector.value)).toEqual(bytesOf(vector.canonical));
      expect(framing.encodeHead(vector.value)).toEqual(bytesOf(vector.head));
      const payload = bytesOf(vector.head).subarray(framing.FRAME_PREFIX_SIZE);
      expect(framing.decodeHead(payload)).toEqual(vector.value);
    });
  }

  it('refuses a head that is too large or not an object', () => {
    expect(() =>
      framing.encodeHead({ big: 'x'.repeat(framing.MAX_HEAD_BYTES) })
    ).toThrow(/size limit/);
    expect(() => framing.decodeHead(utf8('[1]'))).toThrow(/object/);
    expect(() => framing.decodeHead(utf8('{'))).toThrow(/JSON/);
  });
});

describe('close', () => {
  for (const vector of vectors.close_texts) {
    it(`close text ${JSON.stringify(vector.text).slice(0, 24)}`, () => {
      if (vector.code !== null) {
        expect(framing.closeText(vector.code, vector.reason)).toBe(vector.text);
      }
      const parsed = framing.parseCloseText(vector.text);
      expect(parsed === null ? null : [parsed.code, parsed.reason]).toEqual(
        vector.parsed
      );
    });
  }

  it('cuts a close text on a character boundary', () => {
    const accented = String.fromCodePoint(0xe9);
    const text = framing.closeText(framing.CLOSE_NORMAL, accented.repeat(200));
    expect(utf8(text).length).toBeLessThanOrEqual(
      framing.MAX_CLOSE_REASON_BYTES
    );
    expect(text).not.toContain(String.fromCodePoint(0xfffd));
  });

  it('refuses other text', () => {
    for (const text of [
      '',
      'bye',
      '100 short',
      '10000 long',
      'abcd word',
      '-100 x',
    ]) {
      expect(framing.parseCloseText(text)).toBeNull();
    }
    expect(framing.parseCloseText('1000 ')).toEqual({ code: 1000, reason: '' });
  });

  it('round-trips a close frame', () => {
    const frame = framing.encodeCloseFrame(framing.CLOSE_REVOKED, 'revoked');
    const payload = frame.subarray(framing.FRAME_PREFIX_SIZE);
    expect(fromUtf8(payload)).toBe('{"code":4001,"reason":"revoked"}');
    expect(framing.decodeCloseFrame(payload)).toEqual({
      code: 4001,
      reason: 'revoked',
    });
    expect(() =>
      framing.decodeCloseFrame(utf8('{"code":true,"reason":""}'))
    ).toThrow(/malformed/);
    expect(() =>
      framing.decodeCloseFrame(utf8('{"code":1.5,"reason":""}'))
    ).toThrow(/malformed/);
  });
});
