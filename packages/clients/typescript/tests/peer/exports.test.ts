import { existsSync, readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const root = new URL('../../', import.meta.url);
const manifest = JSON.parse(
  readFileSync(new URL('package.json', root), 'utf8')
) as {
  exports: Record<string, { import: string; types: string }>;
};

describe('peer entry', () => {
  it('exports the stream limit error and relaysOf', async () => {
    const peer = await import('../../src/peer.js');
    expect(typeof peer.PeerStreamLimitError).toBe('function');
    expect(typeof peer.relaysOf).toBe('function');
  });
});

describe('peer entries', () => {
  for (const name of ['peer', 'peer-node', 'peer-browser']) {
    it(`${name} is exported and built`, () => {
      const entry = manifest.exports[`./${name}`];
      expect(entry.import).toBe(`./dist/${name}.js`);
      expect(entry.types).toBe(`./dist/${name}.d.ts`);
      expect(existsSync(new URL(`dist/${name}.js`, root))).toBe(true);
    });
  }
});
