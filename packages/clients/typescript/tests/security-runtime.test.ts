import { describe, expect, it, vi } from 'vitest';

import { createClientFactory } from '../src/runtime';

describe('security runtime defaults', () => {
  it('rejects insecure non-localhost http baseUrl in browser mode', () => {
    const previousWindow = (globalThis as any).window;
    (globalThis as any).window = { location: { origin: 'https://app.example' } };

    try {
      const map = {
        ping: {
          id: 'ping',
          method: 'GET',
          path: '/ping',
          pathParams: [],
          queryParams: [],
          hasBody: false,
        },
      } as const;

      const makeClient = createClientFactory(map);
      expect(() => makeClient({ baseUrl: 'http://example.com' })).toThrow(
        /Insecure HTTP baseUrl is forbidden/
      );
    } finally {
      (globalThis as any).window = previousWindow;
    }
  });

  it('allows localhost http baseUrl in browser mode', () => {
    const previousWindow = (globalThis as any).window;
    (globalThis as any).window = { location: { origin: 'https://app.example' } };

    try {
      const map = {
        ping: {
          id: 'ping',
          method: 'GET',
          path: '/ping',
          pathParams: [],
          queryParams: [],
          hasBody: false,
        },
      } as const;

      const makeClient = createClientFactory(map);
      expect(() => makeClient({ baseUrl: 'http://localhost:8787' })).not.toThrow();
    } finally {
      (globalThis as any).window = previousWindow;
    }
  });

  it('rejects GET bodies by default', async () => {
    const map = {
      ping: {
        id: 'ping',
        method: 'GET',
        path: '/ping',
        pathParams: [],
        queryParams: [],
        hasBody: false,
      },
    } as const;

    const makeClient = createClientFactory(map);
    const client = makeClient({
      baseUrl: 'http://localhost:8787',
      fetchImpl: vi.fn() as typeof fetch,
    });

    await expect(client.request('ping', { body: { ignored: true } } as any)).rejects.toThrow(
      'GET endpoint ping does not accept a request body',
    );
  });
});
