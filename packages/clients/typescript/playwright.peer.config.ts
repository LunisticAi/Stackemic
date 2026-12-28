import { defineConfig } from '@playwright/test';

const port = Number(process.env.STACKEMIC_PEER_PORT);
if (!Number.isInteger(port) || port < 1 || port > 65535) {
  throw new Error('STACKEMIC_PEER_PORT is required; run npm run test:e2e:peer');
}

const browserName = process.env.STACKEMIC_PEER_BROWSER ?? 'chromium';
if (browserName !== 'chromium' && browserName !== 'webkit') {
  throw new Error('STACKEMIC_PEER_BROWSER must be chromium or webkit');
}
// WebKit needs system libraries, so it runs in the Playwright container that `run.mjs` starts.
const remote =
  browserName === 'webkit'
    ? { connectOptions: { wsEndpoint: 'ws://127.0.0.1:3399/' } }
    : {};

export default defineConfig({
  testDir: './tests/peer/browser',
  testMatch: ['peer.spec.ts'],
  timeout: 240_000,
  fullyParallel: false,
  retries: 0,
  reporter: process.env.CI ? 'line' : 'list',
  outputDir: process.env.STACKEMIC_PEER_OUTPUT_DIR,
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    trace: 'retain-on-failure',
    ...remote,
  },
  projects: [{ name: browserName, use: { browserName, headless: true } }],
});
