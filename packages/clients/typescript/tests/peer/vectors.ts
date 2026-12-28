import { readFileSync } from 'node:fs';

import { fromBase64 } from '../../src/peer/bytes.js';

const path = new URL(
  '../../../../stackemic/tests/fixtures/peer-vectors.json',
  import.meta.url
);

/** The shared vectors that the Python tests prove against the Python code. */
export const vectors: any = JSON.parse(readFileSync(path, 'utf8'));

export const bytesOf = (text: string): Uint8Array => fromBase64(text);

/** A byte source that hands out at most `chunk` bytes per read, like a network stream. */
export function chunkedSource(data: Uint8Array, chunk: number) {
  let offset = 0;
  return {
    async read(limit: number): Promise<Uint8Array | null> {
      if (offset >= data.length) {
        return null;
      }
      const size = Math.min(limit, chunk, data.length - offset);
      const out = data.subarray(offset, offset + size);
      offset += size;
      return out;
    },
    async readExact(size: number): Promise<Uint8Array> {
      if (offset + size > data.length) {
        throw new Error('stream ended');
      }
      const out = data.subarray(offset, offset + size);
      offset += size;
      return out;
    },
  };
}
