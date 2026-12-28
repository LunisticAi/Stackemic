import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium } from '@playwright/test';
import { stackemic } from '@lunisticai/stackemic/vite';

const [projectKey, origin, pageDirectory] = process.argv.slice(2);
const packageRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../..'
);
const require = createRequire(import.meta.url);
const plugin = stackemic({ projectKey, verbose: false, startupMaxWaitMs: 0 });
const generated = await plugin.load('/@id/virtual:stackemic');
assert.equal(typeof generated, 'string');
const output = await build({
  bundle: true,
  platform: 'browser',
  format: 'iife',
  write: false,
  stdin: {
    resolveDir: packageRoot,
    contents: `
    import { createStackemic } from 'virtual:stackemic';
    const { BrowserFeedStack } = createStackemic({ baseUrl: ${JSON.stringify(origin + '/api')} });
    window.feed = BrowserFeedStack;
    window.readyCount = 0; window.messages = []; window.errors = []; window.revision = -1;
    const refresh = async () => {
      const snapshot = await BrowserFeedStack.snapshot();
      window.revision = snapshot.revision;
      document.querySelector('#revision').textContent = String(snapshot.revision);
    };
    window.subscription = BrowserFeedStack.live({}, {
      reconnect: { delayMs: 1000, maxDelayMs: 1000, attempts: 2 },
      onReady() { window.readyCount++; void refresh(); },
      onMessage(message) { window.messages.push(message.revision); void refresh(); },
      onStateChange(state) { window.state = state; document.querySelector('#state').textContent = state; },
      onError(error) { window.errors.push(error.code); },
    });
  `,
  },
  plugins: [
    {
      name: 'generated-stackemic',
      setup(builder) {
        builder.onResolve({ filter: /^virtual:stackemic$/ }, () => ({
          path: 'generated',
          namespace: 'stackemic-test',
        }));
        builder.onLoad({ filter: /.*/, namespace: 'stackemic-test' }, () => ({
          contents: generated,
          resolveDir: packageRoot,
        }));
        builder.onResolve(
          { filter: /^@lunisticai\/stackemic\/browser$/ },
          () => ({ path: require.resolve('@lunisticai/stackemic/browser') })
        );
      },
    },
  ],
});
// The server of the app sends the page. Chromium blocks a connection to a loopback address
// from a page that a test injects, because it does not know the address of that page.
await writeFile(
  path.join(pageDirectory, 'bundle.js'),
  output.outputFiles[0].text
);
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  const pageErrors = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));
  await page.goto(origin + '/test-ui');
  await page.waitForFunction(
    () => window.readyCount === 1 && window.revision === 0
  );
  await page.evaluate(() => window.feed.publish({ id: 1, revision: 1 }));
  await page.waitForFunction(
    () => window.messages.includes(1) && window.revision === 1
  );
  await page.evaluate(() => window.feed.disconnect());
  await page.waitForFunction(() => window.state === 'reconnecting');
  await page.evaluate(() => window.feed.publish({ id: 2, revision: 2 }));
  await page.waitForFunction(
    () => window.readyCount === 2 && window.revision === 2
  );
  assert.equal(await page.locator('#revision').textContent(), '2');
  assert.equal(await page.evaluate(() => window.messages.includes(2)), false);
  await page.evaluate(() => window.subscription.dispose());
  assert.equal(await page.locator('#state').textContent(), 'closed');
  await page.evaluate(() => window.feed.publish({ id: 3, revision: 3 }));
  await page.waitForTimeout(1100);
  assert.deepEqual(
    await page.evaluate(() => ({
      ready: window.readyCount,
      revision: window.revision,
      messages: window.messages,
    })),
    { ready: 2, revision: 2, messages: [1] }
  );
  assert.deepEqual(pageErrors, []);
  console.log('browser WebSocket SDK: PASS');
} finally {
  await browser.close();
}
