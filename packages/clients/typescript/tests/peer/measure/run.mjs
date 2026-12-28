// Measure the relay path in Chromium, or with --android in the WebView of the API 36 emulator.
// --relay-config FILE passes a configuration to iroh-relay. All parts run on one machine, so the
// numbers show the cost of the protocol and the engine, not of a real network.
import { execFile } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs, promisify } from 'node:util';

import { chromium } from '@playwright/test';

import { serve, startFixture, startRelay, stopAll } from '../harness.mjs';
import { bootEmulator, followSteps, startApp } from '../webview/android.mjs';
import {
  CODE_SERVER_PORT,
  PAGE_FILE,
  measurePage,
  startCodeServer,
} from './code-server.mjs';

const HOST = fileURLToPath(new URL('../webview/', import.meta.url));
const exec = promisify(execFile);

async function inChromium(proof) {
  writeFileSync(path.join(HOST, 'public/proof.json'), JSON.stringify(proof));
  if (!existsSync(path.join(HOST, 'node_modules')))
    await exec('npm', ['ci'], { cwd: HOST });
  await exec('npx', ['vite', 'build'], {
    cwd: HOST,
    env: { ...process.env, STACKEMIC_PAGE: 'bench' },
  });
  const server = await serve(HOST, ['www']);
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const result = new Promise((resolve, reject) => {
      const timer = setTimeout(
        () => reject(new Error('the page gave no result')),
        1_800_000
      );
      page.on('console', (message) => {
        const text = message.text();
        if (!text.startsWith('PROOF ')) return;
        console.error(text);
        const report = JSON.parse(text.slice('PROOF '.length));
        if (report.step === 'progress' || report.step === 'csp') return;
        clearTimeout(timer);
        if (report.step === 'bench') resolve(report);
        else reject(new Error(report.error));
      });
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/www/index.html`);
    return await result;
  } finally {
    await browser.close();
  }
}

async function inAndroid(proof) {
  const emulator = await bootEmulator(36);
  try {
    await startApp(proof, { page: 'bench' });
    const report = await followSteps(async (next) => {
      if (next.step === 'failed') throw new Error(next.error);
      return next.step === 'bench' ? next : undefined;
    });
    return { ...report, webview: emulator.webview };
  } finally {
    await emulator.stop();
  }
}

function table({ call, stream, page }) {
  const rows = [
    ['Call round trip, median', `${call.medianMs} ms`],
    ['Call round trip, 95th percentile', `${call.p95Ms} ms`],
    ['Throughput of one stream', `${stream.mibPerSecond} MiB/s`],
    ...Object.entries(page).map(([streams, seconds]) => [
      `code-server page, ${streams} streams`,
      `${seconds} s`,
    ]),
  ];
  return [
    '| Measure | Value |',
    '| --- | --- |',
    ...rows.map((row) => `| ${row.join(' | ')} |`),
  ].join('\n');
}

const { values } = parseArgs({
  options: { android: { type: 'boolean' }, 'relay-config': { type: 'string' } },
});
if (!existsSync(PAGE_FILE)) {
  mkdirSync(path.dirname(PAGE_FILE), { recursive: true });
  writeFileSync(PAGE_FILE, JSON.stringify(await measurePage(), null, 2));
}
const { gets } = JSON.parse(readFileSync(PAGE_FILE, 'utf8'));
mkdirSync(path.join(HOST, 'public'), { recursive: true });
const codeServer = await startCodeServer();
try {
  await startRelay({ configPath: values['relay-config'] });
  const fixture = startFixture([
    ...['--light-stream-budget', '32'],
    ...['--tunnel-target', `127.0.0.1:${CODE_SERVER_PORT}`],
  ]);
  if ((await fixture.read()).ready !== true)
    throw new Error('the fixture did not start');
  const invite = { op: 'invite', roles: ['browser'], ttl_seconds: 3600 };
  const { ticket } = await fixture.send(invite);
  const routes = await fixture.send({ op: 'routes' });
  const admin = (await fixture.send({ op: 'address', node: 'admin' })).node_id;
  const proof = { ticket, routes, admin, gets };
  console.log(table(await (values.android ? inAndroid : inChromium)(proof)));
} finally {
  await stopAll();
  await codeServer.stop();
}
