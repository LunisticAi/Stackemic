import { execFileSync } from 'node:child_process';
import {
  chmodSync,
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

const manifest = fileURLToPath(new URL('../../package.json', import.meta.url));

// Writes the files of a real build. wasm-pack adds a .gitignore that hides them from npm pack,
// unless it gets --no-gitignore.
const WASM_PACK = `#!/usr/bin/env node
import { mkdirSync, writeFileSync } from 'node:fs';
mkdirSync('wasm', { recursive: true });
if (!process.argv.includes('--no-gitignore')) writeFileSync('wasm/.gitignore', '*');
for (const name of ['iroh_wasm.js', 'iroh_wasm.d.ts', 'iroh_wasm_bg.wasm', 'iroh_wasm_bg.wasm.d.ts'])
  writeFileSync('wasm/' + name, 'x');
`;

describe.skipIf(process.platform === 'win32')('package content', () => {
  let folder: string;

  beforeEach(() => {
    folder = mkdtempSync(join(tmpdir(), 'stackemic-package-'));
    copyFileSync(manifest, join(folder, 'package.json'));
    mkdirSync(join(folder, 'bin'));
    writeFileSync(join(folder, 'bin', 'wasm-pack'), WASM_PACK);
    chmodSync(join(folder, 'bin', 'wasm-pack'), 0o755);
  });

  afterEach(() => rmSync(folder, { recursive: true, force: true }));

  it('packs the WebAssembly module after build:wasm', () => {
    const env = {
      ...process.env,
      PATH: join(folder, 'bin') + delimiter + process.env.PATH,
    };
    const npm = (...args: string[]) =>
      execFileSync('npm', args, { cwd: folder, env, encoding: 'utf8' });

    npm('run', 'build:wasm', '--silent');
    const [packed] = JSON.parse(
      npm('pack', '--dry-run', '--ignore-scripts', '--json')
    ) as { files: { path: string }[] }[];

    expect(packed.files.map(({ path }) => path)).toEqual(
      expect.arrayContaining([
        'wasm/iroh_wasm.js',
        'wasm/iroh_wasm.d.ts',
        'wasm/iroh_wasm_bg.wasm',
      ])
    );
  }, 30_000);
});
