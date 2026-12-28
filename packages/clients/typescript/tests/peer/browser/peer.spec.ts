import { expect, test, type Page } from '@playwright/test';

const required = (name: string): string => {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is required; run npm run test:e2e:peer`);
  return value;
};

type PeerResult = {
  ok: boolean;
  error?: string;
  nodeId?: string;
  chunks?: string[];
  closeCode?: number;
  echo?: unknown;
  answer?: unknown;
  relays?: string[];
  strictRefusal?: string | null;
  boundMs?: number;
  relayUrl?: string | null;
  dialError?: string | null;
};

const fixtureQuery = () =>
  new URLSearchParams({
    ticket: required('STACKEMIC_PEER_TICKET'),
    routes: required('STACKEMIC_PEER_ROUTES'),
    admin: required('STACKEMIC_PEER_ADMIN'),
  });

const peerResult = async (page: Page): Promise<PeerResult> =>
  (
    await page.waitForFunction(
      () => (window as unknown as { __peerResult?: unknown }).__peerResult,
      null,
      { timeout: 120_000, polling: 500 }
    )
  ).jsonValue() as Promise<PeerResult>;

test('a browser light member joins through a relay and reopens from IndexedDB', async ({
  page,
}) => {
  page.on('console', (message) => console.log(`[page] ${message.text()}`));
  page.on('pageerror', (error) => console.log(`[page error] ${error.message}`));
  page.on('requestfailed', (request) =>
    console.log(`[request failed] ${request.url()} ${request.failure()?.errorText}`)
  );
  const query = fixtureQuery();
  const result = () => peerResult(page);

  await page.goto(`/tests/peer/browser/page.html?${query}`, {
    waitUntil: 'domcontentloaded',
  });
  const joined = await result();
  expect(joined.ok, joined.error).toBe(true);
  expect((joined.chunks ?? []).join('')).toMatch(
    /"n": ?0[\s\S]*"n": ?1[\s\S]*"n": ?2/
  );
  expect(joined.closeCode).toBe(1000);
  // The relay of the browser comes from the ticket; an http relay needs allowInsecure.
  expect((joined.relays ?? []).map((url) => url.replace(/\/$/, ''))).toEqual([
    required('STACKEMIC_PEER_EXPECTED_RELAY'),
  ]);
  expect(joined.strictRefusal).toMatch(/no relay that a browser can reach/);
  expect(joined.echo).toEqual({ type: 'text', data: 'echo:hello' });

  query.set('run', 'reopen');
  await page.goto(`/tests/peer/browser/page.html?${query}`, {
    waitUntil: 'domcontentloaded',
  });
  const reopened = await result();
  expect(reopened.ok, reopened.error).toBe(true);
  expect(reopened.nodeId).toBe(joined.nodeId);
  expect(reopened.answer).toEqual({ value: 'again' });
});

test('the browser endpoint starts when no relay answers', async ({ page }) => {
  const query = fixtureQuery();
  query.set('run', 'unreachable');
  await page.goto(`/tests/peer/browser/page.html?${query}`, {
    waitUntil: 'domcontentloaded',
  });

  const result = await peerResult(page);

  expect(result.ok, result.error).toBe(true);
  expect(result.boundMs).toBeGreaterThanOrEqual(4_900);
  expect(result.boundMs).toBeLessThan(15_000);
  expect(result.relayUrl).toBeNull();
  expect(result.dialError).toBe('PeerUnavailableError');
});
