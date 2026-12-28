// What the browser, WebView and measurement runners share: a local Iroh relay, the Python fixture
// behind it, a static server for the built package, and the cleanup. The runners need
// `iroh-relay` on PATH (`cargo install iroh-relay --version 1.2.0 --locked --features server`).
import { spawn } from 'node:child_process';
import { createReadStream, readFileSync, statSync } from 'node:fs';
import { createServer } from 'node:http';
import { connect } from 'node:net';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

export const PACKAGE_ROOT = fileURLToPath(new URL('../..', import.meta.url));
export const WORKSPACE_ROOT = path.resolve(PACKAGE_ROOT, '../../..');
export const RELAY_PORT = 3340;
export const RELAY_URL = `http://127.0.0.1:${RELAY_PORT}`;
const FIXTURE =
  'packages/clients/typescript/tests/peer/fixtures/full_member.py';
const TYPES = {
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.mjs': 'text/javascript',
  '.wasm': 'application/wasm',
  '.json': 'application/json',
};

const children = [];
const fixtures = [];
const servers = [];

function portOpen(port) {
  return new Promise((resolve) => {
    const socket = connect(port, '127.0.0.1');
    socket.once('connect', () => {
      socket.destroy();
      resolve(true);
    });
    socket.once('error', () => resolve(false));
  });
}

export async function startRelay({ configPath } = {}) {
  if (await portOpen(RELAY_PORT)) {
    throw new Error(
      `port ${RELAY_PORT} is in use: stop the process that holds it`
    );
  }
  const args = ['--dev', ...(configPath ? ['--config-path', configPath] : [])];
  const child = spawn(process.env.IROH_RELAY_BIN || 'iroh-relay', args, {
    stdio: ['ignore', 'inherit', 'inherit'],
  });
  children.push(child);
  const deadline = Date.now() + 30_000;
  while (!(await portOpen(RELAY_PORT))) {
    if (child.exitCode !== null) throw new Error('iroh-relay exited');
    if (Date.now() > deadline) throw new Error('iroh-relay did not start');
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
}

/** Start the fixture behind the relay. `args` are more options of `full_member.py`. */
export function startFixture(args = []) {
  // `STACKEMIC_PEER_PYTHON` names the interpreter command; the default is `uv run python`.
  const [command, ...prefix] = (
    process.env.STACKEMIC_PEER_PYTHON || 'uv run python'
  ).split(' ');
  const child = spawn(
    command,
    [...prefix, FIXTURE, '--relay', RELAY_URL, ...args],
    {
      cwd: WORKSPACE_ROOT,
      stdio: ['pipe', 'pipe', 'inherit'],
    }
  );
  children.push(child);
  const answers = [];
  const waiting = [];
  createInterface({ input: child.stdout }).on('line', (line) => {
    const value = JSON.parse(line);
    const next = waiting.shift();
    if (next) next(value);
    else answers.push(value);
  });
  const read = () =>
    answers.length > 0
      ? Promise.resolve(answers.shift())
      : new Promise((resolve, reject) => {
          const timer = setTimeout(
            () => reject(new Error('fixture gave no answer')),
            180_000
          );
          waiting.push((value) => {
            clearTimeout(timer);
            resolve(value);
          });
          child.once('exit', () => reject(new Error('fixture exited')));
        });
  const send = async (command) => {
    child.stdin.write(`${JSON.stringify(command)}\n`);
    const value = await read();
    if (typeof value.error === 'string') throw new Error(value.error);
    return value;
  };
  const fixture = { child, read, send };
  fixtures.push(fixture);
  return fixture;
}

/** Serve the files under the `served` directories of `packageRoot` on a free loopback port. */
export function serve(packageRoot, served) {
  const server = createServer((request, response) => {
    const url = new URL(request.url ?? '/', 'http://127.0.0.1');
    const relative = path
      .normalize(decodeURIComponent(url.pathname))
      .replace(/^\/+/, '');
    const file = path.join(packageRoot, relative);
    const allowed = served.some((root) => relative.startsWith(`${root}/`));
    if (
      !allowed ||
      !file.startsWith(packageRoot) ||
      !statSync(file, { throwIfNoEntry: false })?.isFile()
    ) {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(200, {
      'content-type': TYPES[path.extname(file)] ?? 'application/octet-stream',
    });
    createReadStream(file).pipe(response);
  });
  servers.push(server);
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

/** Start the Playwright server in its container and wait for its port. */
export async function startWebKitServer() {
  const port = 3399;
  const version = JSON.parse(
    readFileSync(
      path.join(PACKAGE_ROOT, 'node_modules/@playwright/test/package.json'),
      'utf8'
    )
  ).version;
  if (await portOpen(port)) {
    throw new Error(`port ${port} is in use: stop the process that holds it`);
  }
  const child = spawn(
    'docker',
    [
      ...['run', '--rm', '--init', '--network', 'host', '--user', 'pwuser'],
      ...['--workdir', '/home/pwuser', '--name', 'stackemic-webkit'],
      `mcr.microsoft.com/playwright:v${version}-noble`,
      ...[
        '/bin/sh',
        '-c',
        `npx -y playwright@${version} run-server --port ${port} --host 127.0.0.1`,
      ],
    ],
    { stdio: ['ignore', 'pipe', 'inherit'] }
  );
  children.push(child);
  // The port opens before the server answers, so wait for the line that names it.
  await new Promise((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new Error('the WebKit server did not start')),
      600_000
    );
    createInterface({ input: child.stdout }).on('line', (line) => {
      if (!line.includes('Listening on')) return;
      clearTimeout(timer);
      resolve();
    });
    child.once('exit', () => reject(new Error('the WebKit container exited')));
  });
}

/** Stop every fixture, process and server that this module started. */
export async function stopAll() {
  for (const { child } of fixtures.splice(0)) {
    if (child.exitCode !== null) continue;
    child.stdin.write(`${JSON.stringify({ op: 'stop' })}\n`);
    await new Promise((resolve) => {
      child.once('exit', resolve);
      setTimeout(resolve, 15_000);
    });
  }
  for (const child of children.splice(0)) {
    if (child.exitCode === null) child.kill();
  }
  for (const server of servers.splice(0)) server.close();
}
