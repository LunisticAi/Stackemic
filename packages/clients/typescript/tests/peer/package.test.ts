import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const manifest = JSON.parse(
  readFileSync(new URL('../../package.json', import.meta.url), 'utf8')
) as {
  exports: Record<string, string | { types: string; import: string }>;
};

describe('package exports', () => {
  it('lets a bundled app import the WebAssembly module', () => {
    expect(manifest.exports['./wasm']).toMatchObject({
      types: './wasm/iroh_wasm.d.ts',
      import: './wasm/iroh_wasm.js',
    });
  });

  it('lets a bundled app import the .wasm file as an asset', () => {
    expect(manifest.exports['./wasm/iroh_wasm_bg.wasm']).toBe(
      './wasm/iroh_wasm_bg.wasm'
    );
  });
});
