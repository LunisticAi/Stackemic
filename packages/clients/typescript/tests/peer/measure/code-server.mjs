// What one code-server page needs: the TCP connections open at the same time, the requests and
// the bytes. One tunneled TCP connection is one peer stream. Needs Docker.
// node tests/peer/measure/code-server.mjs
import { execFile } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { connect, createServer } from 'node:net';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { promisify } from 'node:util';

import { chromium } from '@playwright/test';

import { WORKSPACE_ROOT } from '../harness.mjs';

export const CODE_SERVER_PORT = 18080;
export const PAGE_FILE = path.join(
  WORKSPACE_ROOT,
  '.test-data/code-server-page.json'
);
const IMAGE = 'codercom/code-server:4.151.0-resolute';
const QUIET_MS = 5_000;
const exec = promisify(execFile);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Start code-server on loopback and wait until it answers. `stop` removes the container. */
export async function startCodeServer() {
  const { stdout } = await exec('docker', [
    ...['run', '-d', '--rm', '-p', `127.0.0.1:${CODE_SERVER_PORT}:8080`, IMAGE],
    ...['--auth', 'none', '--bind-addr', '0.0.0.0:8080'],
  ]);
  const stop = () => exec('docker', ['stop', stdout.trim()]);
  const deadline = Date.now() + 120_000;
  for (;;) {
    const up = await fetch(`http://127.0.0.1:${CODE_SERVER_PORT}/healthz`)
      .then((response) => response.ok)
      .catch(() => false);
    if (up) return { stop };
    if (Date.now() > deadline) {
      await stop();
      throw new Error('code-server did not start');
    }
    await sleep(500);
  }
}

/** A TCP proxy that counts the connections and the bytes of both directions. */
function countingProxy(counts) {
  let open = 0;
  const server = createServer((client) => {
    const upstream = connect(CODE_SERVER_PORT, '127.0.0.1');
    counts.total += 1;
    open += 1;
    counts.highest = Math.max(counts.highest, open);
    client.on('data', (chunk) => (counts.bytes += chunk.length));
    upstream.on('data', (chunk) => (counts.bytes += chunk.length));
    client.pipe(upstream).pipe(client);
    client.once('close', () => {
      open -= 1;
      upstream.destroy();
    });
    client.on('error', () => upstream.destroy());
    upstream.on('error', () => client.destroy());
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

export async function measurePage() {
  const counts = { highest: 0, total: 0, bytes: 0 };
  const paths = new Map();
  const reading = [];
  let websockets = 0;
  let lastRequest = Date.now();
  const codeServer = await startCodeServer();
  const proxy = await countingProxy(counts);
  const browser = await chromium.launch();
  const quiet = async () => {
    while (Date.now() - lastRequest < QUIET_MS) await sleep(250);
  };
  try {
    const context = await browser.newContext();
    context.on('request', () => (lastRequest = Date.now()));
    context.on('response', (response) => {
      if (response.request().method() !== 'GET' || response.status() !== 200)
        return;
      const url = new URL(response.url());
      // A blob: URL is data of the page itself: it crosses no connection.
      if (url.protocol !== 'http:') return;
      const read = response.body().then((body) => {
        paths.set(url.pathname + url.search, body.length);
      });
      reading.push(read.catch(() => undefined));
    });
    const page = await context.newPage();
    page.on('websocket', () => (websockets += 1));
    await page.goto(`http://127.0.0.1:${proxy.address().port}/`);
    await page.locator('.monaco-workbench').waitFor({ timeout: 120_000 });
    await quiet();
    await page.keyboard.press('Control+Shift+Backquote');
    await page.locator('.xterm').first().waitFor({ timeout: 60_000 });
    lastRequest = Date.now();
    await quiet();
    await Promise.all(reading);
  } finally {
    await browser.close();
    proxy.close();
    await codeServer.stop();
  }
  return {
    highestOpenConnections: counts.highest,
    totalConnections: counts.total,
    websockets,
    totalBytes: counts.bytes,
    gets: [...paths].map(([path, size]) => ({ path, size })),
  };
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const result = await measurePage();
  mkdirSync(path.dirname(PAGE_FILE), { recursive: true });
  writeFileSync(PAGE_FILE, JSON.stringify(result, null, 2));
  const { gets, ...counts } = result;
  console.log(JSON.stringify({ ...counts, gets: gets.length }));
}
