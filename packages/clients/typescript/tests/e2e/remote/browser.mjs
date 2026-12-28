// A page of a frontend origin calls an application on another origin with the generated client.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium } from '@playwright/test';
import { stackemic } from '@lunisticai/stackemic/vite';

const config = JSON.parse(process.env.STACKEMIC_REMOTE_E2E);
const packageRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../..'
);
const require = createRequire(import.meta.url);
const plugin = stackemic({
  projectKey: config.projectKey,
  verbose: false,
  startupMaxWaitMs: 0,
});
const generated = await plugin.load('/@id/virtual:stackemic');
assert.equal(typeof generated, 'string');

const pageSource = `
import { createStackemic } from 'virtual:stackemic';

const api = ${JSON.stringify(config.api)};
// Without the startup wait, a call that the browser blocks fails at once.
const apiFor = (headers) =>
  createStackemic({ baseUrl: api + '/api', defaultHeaders: headers, startup: false });

const outcome = async (call) => {
  try {
    return { data: await call() };
  } catch (error) {
    return { status: error.status ?? 0, name: error.name, requestId: error.requestId };
  }
};

window.me = (headers) => outcome(() => apiFor(headers).RemoteUsersStack.me());
window.save = (headers, key) =>
  outcome(() => apiFor(headers).RemoteUsersStack.save({ note: 'hello' }, { headers: { 'Idempotency-Key': key } }));

window.listen = (token) => new Promise((resolve) => {
  const messages = [];
  const { RemoteUsersStack } = createStackemic({ baseUrl: api + '/api', websocket: { getToken: () => token } });
  const subscription = RemoteUsersStack.live({}, {
    reconnect: false,
    onMessage(message) { messages.push(message); subscription.dispose(); resolve({ messages }); },
    onError(error) { resolve({ error: error.code ?? String(error) }); },
  });
  setTimeout(() => resolve({ error: 'timeout', messages }), 5000);
});

const rpc = async (url, headers, body, session) => {
  const response = await fetch(url, {
    method: 'POST',
    headers: {
      accept: 'application/json, text/event-stream',
      'content-type': 'application/json',
      ...(session ? { 'mcp-session-id': session, 'mcp-protocol-version': '2025-06-18' } : {}),
      ...headers,
    },
    body: JSON.stringify({ jsonrpc: '2.0', ...body }),
  });
  const text = await response.text();
  const data = text.split('\\n').find((line) => line.startsWith('data: '))?.slice(6) ?? text;
  return {
    status: response.status,
    session: response.headers.get('mcp-session-id'),
    challenge: response.headers.get('www-authenticate'),
    body: data ? JSON.parse(data) : null,
  };
};

window.mcp = async (url, headers) => {
  const opened = await rpc(url, headers, {
    id: 1,
    method: 'initialize',
    params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'page', version: '1' } },
  });
  if (opened.status !== 200) return { status: opened.status, challenge: opened.challenge };
  await rpc(url, headers, { method: 'notifications/initialized' }, opened.session);
  const listed = await rpc(url, headers, { id: 2, method: 'tools/list', params: {} }, opened.session);
  const tool = listed.body.result.tools.find((item) => item.name.endsWith('_me'));
  const called = await rpc(url, headers, {
    id: 3, method: 'tools/call', params: { name: tool.name, arguments: {} },
  }, opened.session);
  return {
    status: called.status,
    session: Boolean(opened.session),
    result: called.body.result.structuredContent,
  };
};
window.mcpBlocked = async (url, headers) => {
  try { await window.mcp(url, headers); return 'readable'; } catch (error) { return error.name; }
};
window.metadata = async (url) => (await fetch(url)).json();
`;

const output = await build({
  bundle: true,
  platform: 'browser',
  format: 'iife',
  write: false,
  stdin: { resolveDir: packageRoot, contents: pageSource },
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
await writeFile(
  path.join(config.pageDirectory, 'bundle.js'),
  output.outputFiles[0].text
);
await writeFile(
  path.join(config.pageDirectory, 'index.html'),
  '<!doctype html><title>remote</title><script src="/bundle.js"></script>'
);

const bearer = (token) => ({ Authorization: `Bearer ${token}` });
const credentials = {
  'application token': bearer(config.tokens.own),
  'external token': bearer(config.tokens.external),
  'API key': { 'X-API-Key': config.apiKey },
};
// The names exist only in this browser, so the origins are those of a real deployment.
const browser = await chromium.launch({
  headless: true,
  args: ['--host-resolver-rules=MAP *.example.test 127.0.0.1'],
});
try {
  const context = await browser.newContext({ ignoreHTTPSErrors: true });
  const open = async (origin) => {
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.goto(`${origin}/index.html`);
    await page.waitForFunction(() => typeof window.me === 'function');
    assert.equal(await page.evaluate(() => location.origin), origin);
    assert.deepEqual(errors, []);
    return page;
  };
  const page = await open(config.frontend);
  const foreign = await open(config.foreign);

  if (config.mode === 'application') {
    for (const [name, headers] of Object.entries(credentials)) {
      const me = await page.evaluate((value) => window.me(value), headers);
      assert.deepEqual(me, { data: { name: 'ada' } }, name);
      const saved = await page.evaluate((value) => window.save(value, 'key-1'), headers);
      assert.deepEqual(saved, { data: { name: 'ada', note: 'hello', key: 'key-1' } }, name);
    }
    const refused = {
      'no credential': {},
      'another audience': bearer(config.tokens.otherAudience),
      'expired token': bearer(config.tokens.expired),
      'unknown key': { 'X-API-Key': config.unknownKey },
    };
    for (const [name, headers] of Object.entries(refused)) {
      const answer = await page.evaluate((value) => window.me(value), headers);
      assert.equal(answer.status, 403, `${name}: ${JSON.stringify(answer)}`);
      assert.ok(answer.requestId, `${name}: the page cannot read X-Request-ID`);
    }
    for (const token of [config.tokens.own, config.tokens.external]) {
      const live = await page.evaluate((value) => window.listen(value), token);
      assert.deepEqual(live, { messages: [{ name: 'ada' }] });
    }
    const unread = await foreign.evaluate((value) => window.me(value), credentials['API key']);
    assert.ok(unread.data === undefined && !unread.status, JSON.stringify(unread));
  }

  for (const [name, headers] of Object.entries(credentials)) {
    const result = await page.evaluate(
      ([url, value]) => window.mcp(url, value),
      [`${config.api}/mcp/tools`, headers]
    );
    assert.deepEqual(result, { status: 200, session: true, result: { name: 'ada' } }, name);
  }
  const anonymous = await page.evaluate((url) => window.mcp(url, {}), `${config.api}/mcp/tools`);
  assert.deepEqual(anonymous, { status: 401, challenge: 'Bearer' });

  // The sign-in of a page: read the challenge, follow it to the metadata, send the token.
  const signIn = await page.evaluate((url) => window.mcp(url, {}), `${config.api}/mcp/oauth`);
  assert.equal(signIn.status, 401);
  const metadataUrl = /resource_metadata="([^"]+)"/.exec(signIn.challenge)[1];
  const metadata = await page.evaluate((url) => window.metadata(url), metadataUrl);
  assert.equal(metadata.resource, `${config.api}/mcp/oauth`);
  assert.deepEqual(
    metadata.authorization_servers.map((url) => url.replace(/\/$/, '')),
    [config.issuer]
  );
  const signedIn = await page.evaluate(
    ([url, value]) => window.mcp(url, value),
    [metadata.resource, bearer(config.tokens.server)]
  );
  assert.deepEqual(signedIn, { status: 200, session: true, result: { name: 'ada' } });

  const blocked = await foreign.evaluate(
    ([url, value]) => window.mcpBlocked(url, value),
    [`${config.api}/mcp/tools`, credentials['API key']]
  );
  assert.equal(blocked, 'TypeError');
  console.log(`remote page (${config.mode}): PASS`);
} finally {
  await browser.close();
}
