import { defineConfig } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

// Browser tests must not discover or remove registrations from the user's cache.
process.env.STACKEMIC_CACHE_DIR ??= fileURLToPath(
  new URL('../../../.test-data/devtools-browser-cache', import.meta.url),
);
mkdirSync(process.env.STACKEMIC_CACHE_DIR, { recursive: true });

const host = '127.0.0.1';
const port = Number(process.env.PLAYWRIGHT_DEVTOOLS_PORT || '5174');
const baseURL = `http://${host}:${port}`;
const existingServiceOnly = process.env.PLAYWRIGHT_DEVTOOLS_EXISTING_SERVICE === '1';

export default defineConfig({
  testDir: './tests',
  testMatch: ['**/*.e2e.ts'],
  use: { baseURL },
  webServer: existingServiceOnly ? undefined : {
    command: process.env.PLAYWRIGHT_DEVTOOLS_BUILT === '1'
      ? `node dist/server/cli.js --host ${host} --port ${port}`
      : `npm run dev -- --host ${host} --port ${port}`,
    port,
    reuseExistingServer: !process.env.CI,
  },
});
