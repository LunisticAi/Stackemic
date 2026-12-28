import { defineConfig } from 'vite';
import { stackemic } from '@lunisticai/stackemic/vite';

export default defineConfig({
  plugins: [stackemic({ projectKey: 'minimal-app' })],
  server: {
    port: 5174
  }
});
