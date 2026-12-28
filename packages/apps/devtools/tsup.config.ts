import { defineConfig } from 'tsup'

export default defineConfig({
  entry: ['src/server/cli.ts'],
  format: ['esm'],
  platform: 'node',
  target: 'node24',
  outDir: 'dist/server',
  clean: true,
  dts: false,
  sourcemap: false,
  splitting: false,
  noExternal: ['@lunisticai/stackemic'],
})
