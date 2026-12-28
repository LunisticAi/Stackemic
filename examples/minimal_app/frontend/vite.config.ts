import { defineConfig } from 'vite';
import { stackemic } from '@stackemic/typescript/vite';

export default defineConfig({
  plugins: [stackemic({ projectKey: 'minimal-app' })],
  server: {
    port: 5174
  }
});
