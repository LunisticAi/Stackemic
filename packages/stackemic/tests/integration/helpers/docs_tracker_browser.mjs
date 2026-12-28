// Run the published frontend with real backend responses over a stdio bridge.
// Playwright intercepts requests; no listening test or development server is started.
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const [project, repository] = process.argv.slice(2);
const clientRoot = path.join(repository, 'packages/clients/typescript');
const { build } = await import(pathToFileURL(path.join(clientRoot, 'node_modules/esbuild/lib/main.js')));
const { chromium } = await import(pathToFileURL(path.join(clientRoot, 'node_modules/@playwright/test/index.mjs')));
const artifact = JSON.parse(await readFile(path.join(project, 'client_artifacts.json'), 'utf8'));
const { stackemic } = await import(pathToFileURL(path.join(clientRoot, 'dist/vite.js')));
const plugin = stackemic({ projectKey: 'tracker', verbose: false });
// Resolve the real Vite module against the test backend's own published cache.
await plugin.config({}, { command: 'build', mode: 'production' });
const generated = await plugin.load('/@id/virtual:stackemic');
const bundle = await build({
  entryPoints: [path.join(project, 'consumer.ts')],
  bundle: true,
  write: false,
  format: 'esm',
  nodePaths: [path.join(clientRoot, 'node_modules')],
  plugins: [{
    name: 'documented-stackemic-module',
    setup(builder) {
      builder.onResolve({ filter: /^(virtual:)?stackemic$/ }, () => ({ path: 'client', namespace: 'docs' }));
      builder.onLoad({ filter: /.*/, namespace: 'docs' }, () => ({
        contents: generated,
        resolveDir: clientRoot,
      }));
      builder.onResolve({ filter: /^@lunisticai\/stackemic\/browser$/ }, () => ({
        path: path.join(clientRoot, 'dist/browser.js'),
      }));
    },
  }],
});
assert.ok(artifact.exports.TaskStack);
const input = createInterface({ input: process.stdin });
const waiting = new Map();
input.on('line', (line) => {
  const response = JSON.parse(line);
  waiting.get(response.id)?.(response);
  waiting.delete(response.id);
});
let nextId = 0;
let failNextRead = false;
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1000, height: 700 } });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('http://tracker.test/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname === '/') {
      return route.fulfill({ contentType: 'text/html', body: '<div id="app"></div><script type="module" src="/main.js"></script>' });
    }
    if (url.pathname === '/main.js') {
      return route.fulfill({ contentType: 'text/javascript', body: bundle.outputFiles[0].text });
    }
    if (failNextRead && request.method() === 'GET') {
      failNextRead = false;
      return route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"Temporary outage"}' });
    }
    const id = nextId++;
    const reply = new Promise((resolve) => waiting.set(id, resolve));
    process.stdout.write(JSON.stringify({ id, method: request.method(), path: url.pathname + url.search, body: request.postData() }) + '\n');
    const response = await reply;
    return route.fulfill({ status: response.status, contentType: 'application/json', body: response.body });
  });
  await page.goto('http://tracker.test/');
  await page.getByText('Buy oat milk — Done').waitFor();
  await page.getByLabel('Task title').fill('Book dentist');
  await page.getByRole('button', { name: 'Add task' }).click();
  await page.getByText('Book dentist — Open').waitFor();
  await page.reload();
  await page.getByText('Book dentist — Open').waitFor();
  await page.getByRole('button', { name: 'Complete', exact: true }).click();
  await page.getByText('Book dentist — Done').waitFor();
  failNextRead = true;
  await page.getByRole('button', { name: 'Refresh' }).click();
  await page.getByRole('status').filter({ hasText: /503|Temporary outage/ }).waitFor();
  await page.getByRole('button', { name: 'Refresh' }).click();
  await page.getByRole('status').filter({ hasText: '2 task(s)' }).waitFor();
  assert.equal(await page.locator('#tasks li').count(), 2);
  assert.deepEqual(errors, []);
  await page.screenshot({ path: path.join(project, 'tracker-frontend.png'), fullPage: true });
  await writeFile(path.join(project, 'browser-result.json'), JSON.stringify({ rows: 2, created: true, completed: true, reload: true, errorRecovery: true }));
} finally {
  await browser.close();
  input.close();
  process.stdin.pause();
}
