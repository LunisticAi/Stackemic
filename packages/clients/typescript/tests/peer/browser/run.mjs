// The browser proof: a local Iroh relay, the Python fixture behind it, a static server for the
// built package, and Playwright. Needs `npm run build`, `npm run build:wasm` and `iroh-relay`
// on PATH.
import { spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import path from 'node:path';

import {
  PACKAGE_ROOT as packageRoot,
  RELAY_URL as relay,
  WORKSPACE_ROOT,
  serve,
  startFixture,
  startRelay,
  startWebKitServer,
  stopAll,
} from '../harness.mjs';

const testDataRoot = path.join(WORKSPACE_ROOT, '.test-data');
const SERVED = ['dist', 'wasm', 'node_modules/@noble', 'tests/peer/browser'];

mkdirSync(testDataRoot, { recursive: true });
const outputDir = mkdtempSync(path.join(testDataRoot, 'peer-e2e-'));
let succeeded = false;

try {
  if (process.env.STACKEMIC_PEER_BROWSER === 'webkit') await startWebKitServer();
  await startRelay();
  const fixture = startFixture();
  const ready = await fixture.read();
  if (ready.ready !== true) throw new Error('the fixture did not start');
  const ticket = (await fixture.send({ op: 'invite', roles: ['browser'] })).ticket;
  const routes = await fixture.send({ op: 'routes' });
  const admin = (await fixture.send({ op: 'address', node: 'admin' })).node_id;
  const server = await serve(packageRoot, SERVED);
  // The static server runs in this process, so Playwright must not block its event loop.
  const playwright = spawn(
    process.execPath,
    [
      path.join(packageRoot, 'node_modules/@playwright/test/cli.js'),
      'test',
      '--config=playwright.peer.config.ts',
      ...process.argv.slice(2),
    ],
    {
      cwd: packageRoot,
      stdio: 'inherit',
      env: {
        ...process.env,
        STACKEMIC_PEER_PORT: String(server.address().port),
        STACKEMIC_PEER_OUTPUT_DIR: outputDir,
        STACKEMIC_PEER_TICKET: ticket,
        STACKEMIC_PEER_EXPECTED_RELAY: relay,
        STACKEMIC_PEER_ROUTES: JSON.stringify(routes),
        STACKEMIC_PEER_ADMIN: admin,
      },
    }
  );
  const status = await new Promise((resolve, reject) => {
    playwright.once('error', reject);
    playwright.once('exit', (code) => resolve(code));
  });
  succeeded = status === 0;
  process.exitCode = status ?? 1;
} finally {
  await stopAll();
  if (succeeded) rmSync(outputDir, { recursive: true, force: true });
}
