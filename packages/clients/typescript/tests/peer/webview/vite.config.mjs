import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

const local = (file) => fileURLToPath(new URL(file, import.meta.url));

// The app bundles the built package and the WebAssembly module, as an application does.
// STACKEMIC_PAGE=bench bundles the measurement page in place of the proof page.
export default defineConfig({
  root: local(process.env.STACKEMIC_PAGE === 'bench' ? '../measure' : '.'),
  publicDir: local('public'),
  base: './',
  resolve: {
    alias: {
      'peer-browser': local('../../../dist/peer-browser.js'),
      'iroh-wasm': local('../../../wasm/iroh_wasm.js'),
    },
  },
  build: { outDir: local('www'), emptyOutDir: true, assetsInlineLimit: 0 },
});
