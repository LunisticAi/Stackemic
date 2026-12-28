import { existsSync, readFileSync } from 'node:fs';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { newSecretKey } from '../../src/peer.js';
import {
  irohBrowserTransport,
  type IrohWasmModule,
} from '../../src/peer-browser.js';
import { ProtocolError } from '../../src/peer/errors.js';

const relays = ['https://relay.example.com'];

function wasmModule(online: () => Promise<void>) {
  const endpoint = {
    node_id: () => 'node',
    address: () => ({ node_id: 'node', relay_url: null, direct_addresses: [] }),
    connect: vi.fn(),
    online: vi.fn(online),
    close: vi.fn(async () => undefined),
  };
  const module = {
    default: vi.fn(async () => undefined),
    WasmEndpoint: { bind: vi.fn(async () => endpoint) },
  } satisfies IrohWasmModule;
  return { module, endpoint };
}

const bind = (module: IrohWasmModule) =>
  irohBrowserTransport({ relays, module }).bind({
    secretKey: newSecretKey(),
    alpns: [],
  });

describe('browser transport', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('starts the module and waits until the endpoint reaches its relay', async () => {
    let reached = () => {};
    const { module, endpoint } = wasmModule(
      () => new Promise((resolve) => (reached = resolve))
    );
    let bound = false;
    const pending = bind(module).then((value) => {
      bound = true;
      return value;
    });
    await vi.waitFor(() => expect(endpoint.online).toHaveBeenCalledOnce());
    expect(module.default).toHaveBeenCalledOnce();
    expect(bound).toBe(false);

    reached();

    expect((await pending).nodeId).toBe('node');
  });

  it('returns the endpoint after 5 seconds when no relay answers', async () => {
    vi.useFakeTimers();
    const { module } = wasmModule(() => new Promise(() => {}));
    let bound = false;
    const pending = bind(module).then(() => {
      bound = true;
    });

    await vi.advanceTimersByTimeAsync(4_999);
    expect(bound).toBe(false);
    await vi.advanceTimersByTimeAsync(1);

    await pending;
    expect(vi.getTimerCount()).toBe(0);
  });

  it('leaves no timer when the relay answers', async () => {
    vi.useFakeTimers();
    await bind(wasmModule(async () => undefined).module);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('names the import when a JavaScript caller gives no module', () => {
    expect(() =>
      irohBrowserTransport({ relays } as Parameters<
        typeof irohBrowserTransport
      >[0])
    ).toThrow(ProtocolError);
    expect(() =>
      irohBrowserTransport({ relays } as Parameters<
        typeof irohBrowserTransport
      >[0])
    ).toThrow('@stackemic/typescript/wasm');
  });
});

describe('browser transport build', () => {
  it('holds nothing that a bundler must resolve at run time', () => {
    // Metro refuses an import() without a literal, and has no import.meta.url.
    const pending = ['peer-browser.js'];
    const seen = new Set<string>();
    for (let name = pending.pop(); name; name = pending.pop()) {
      if (seen.has(name)) continue;
      seen.add(name);
      const file = new URL(`../../dist/${name}`, import.meta.url);
      expect(existsSync(file)).toBe(true);
      const code = readFileSync(file, 'utf8');
      expect(code).not.toMatch(/\bimport\s*\(/);
      expect(code).not.toContain('import.meta');
      for (const [, chunk] of code.matchAll(/from\s*"\.\/([^"]+)"/g)) {
        pending.push(chunk);
      }
    }
    expect(seen.size).toBeGreaterThan(1);
  });
});
