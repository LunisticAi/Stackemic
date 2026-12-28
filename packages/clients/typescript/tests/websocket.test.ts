import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createStackemicClient } from '../src/browser.js';
import { websocketArtifacts } from './helpers/websocket-artifact.js';

// Written by the Python test_datetime_messages_match_typescript_client_contract.
const datetimeContract = JSON.parse(
  readFileSync(
    new URL('./fixtures/websocket-datetime-contract.json', import.meta.url),
    'utf8'
  )
);

class Socket extends EventTarget {
  readyState = 0;
  protocol = 'stackemic.json.v1';
  close = vi.fn(() => {
    this.readyState = 3;
  });
  send = vi.fn();
  open() {
    this.readyState = 1;
    this.dispatchEvent(new Event('open'));
  }
  message(data: unknown) {
    this.dispatchEvent(
      new MessageEvent('message', { data: JSON.stringify(data) })
    );
  }
  disconnect(code = 1006, reason = '') {
    this.readyState = 3;
    this.dispatchEvent(Object.assign(new Event('close'), { code, reason }));
  }
}

describe('generated WebSocket subscription through browser exports', () => {
  let sockets: Socket[];
  let connect: ReturnType<typeof vi.fn>;
  let stack: any;
  beforeEach(() => {
    vi.useFakeTimers();
    sockets = [];
    connect = vi.fn(() => {
      const socket = new Socket();
      sockets.push(socket);
      return socket;
    });
    stack = createStackemicClient(websocketArtifacts(), {
      websocket: { createSocket: connect },
    } as any).ChangesStack;
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('returns immediately, encodes arguments, and waits for server readiness', async () => {
    const onMessage = vi.fn(),
      onReady = vi.fn(),
      onStateChange = vi.fn();
    const subscription = stack.live_changes(
      { workspace: 'a/b', filter: 'one two' },
      {
        onMessage,
        onReady,
        onStateChange,
      }
    );
    expect(subscription.then).toBeUndefined();
    expect(subscription.state).toBe('connecting');
    await vi.advanceTimersByTimeAsync(0);
    expect(connect).toHaveBeenCalledWith(
      'wss://example.test/api/live/a%2Fb?filter=one+two',
      ['stackemic.json.v1']
    );
    sockets[0].open();
    expect(subscription.state).toBe('open');
    expect(onReady).not.toHaveBeenCalled();
    sockets[0].message({ type: 'ready' });
    sockets[0].message({ type: 'message', data: { revision: 4 } });
    expect(onReady).toHaveBeenCalledOnce();
    expect(onReady).toHaveBeenCalledWith({ reconnected: false });
    expect(onMessage).toHaveBeenCalledWith({ revision: 4 });
    subscription.dispose();
    expect(subscription.state).toBe('closed');
  });

  it('reconnects, signals readiness again, and never delivers old socket events', async () => {
    const onReady = vi.fn(),
      onMessage = vi.fn();
    const subscription = stack.live_changes(
      { workspace: 'x' },
      {
        onReady,
        onMessage,
        reconnect: { delayMs: 10, maxDelayMs: 10, attempts: 2 },
      }
    );
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].message({ type: 'ready' });
    sockets[0].disconnect();
    expect(subscription.state).toBe('reconnecting');
    await vi.advanceTimersByTimeAsync(20);
    expect(sockets).toHaveLength(2);
    sockets[0].message({ type: 'message', data: { revision: 1 } });
    sockets[1].open();
    sockets[1].message({ type: 'ready' });
    expect(onReady).toHaveBeenLastCalledWith({ reconnected: true });
    expect(onMessage).not.toHaveBeenCalled();
    subscription.dispose();
    subscription.dispose();
    expect(sockets[1].close).toHaveBeenCalledOnce();
  });

  it('cancels pending retries and ignores late events after disposal', async () => {
    const onMessage = vi.fn();
    const subscription = stack.live_changes({ workspace: 'x' }, { onMessage });
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].disconnect();
    subscription.dispose();
    sockets[0].message({ type: 'message', data: { revision: 2 } });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(connect).toHaveBeenCalledOnce();
    expect(onMessage).not.toHaveBeenCalled();
  });

  it('does not connect when already aborted', async () => {
    const controller = new AbortController();
    controller.abort();
    const subscription = stack.live_changes(
      { workspace: 'x' },
      { signal: controller.signal }
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(subscription.state).toBe('closed');
    expect(connect).not.toHaveBeenCalled();
  });

  it.each([1000, 1008, 4001, 4401, 4403])(
    'does not retry terminal close %s',
    async (code) => {
      const subscription = stack.live_changes({ workspace: 'x' });
      await vi.advanceTimersByTimeAsync(0);
      sockets[0].open();
      sockets[0].disconnect(code);
      await vi.advanceTimersByTimeAsync(60_000);
      expect(connect).toHaveBeenCalledOnce();
      expect(subscription.state).toBe(code === 1000 ? 'closed' : 'failed');
    }
  );

  it('reports the close code and reason of a mapped server error', async () => {
    const onError = vi.fn();
    const subscription = stack.live_changes({ workspace: 'x' }, { onError });
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].message({ type: 'ready' });
    sockets[0].disconnect(4404, 'run.events_unavailable');
    await vi.advanceTimersByTimeAsync(60_000);
    const [error] = onError.mock.calls[0];
    expect(error.code).toBe('connection');
    expect(error.closeCode).toBe(4404);
    expect(error.closeReason).toBe('run.events_unavailable');
    expect(connect).toHaveBeenCalledOnce();
    expect(subscription.state).toBe('failed');
  });

  it('rejects invalid message shapes and closes without retry', async () => {
    const onError = vi.fn(),
      onMessage = vi.fn();
    const subscription = stack.live_changes(
      { workspace: 'x' },
      { onError, onMessage }
    );
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].message({ type: 'message', data: { revision: 'wrong' } });
    expect(onError).toHaveBeenCalledOnce();
    expect(onMessage).not.toHaveBeenCalled();
    expect(subscription.state).toBe('failed');
  });

  it('reports the JSON pointer of the invalid message field', async () => {
    const onError = vi.fn();
    stack.live_changes({ workspace: 'x' }, { onError });
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].message({ type: 'ready' });
    sockets[0].message({ type: 'message', data: { revision: 'wrong' } });
    const [error] = onError.mock.calls[0];
    expect(error.code).toBe('message');
    expect(error.pointer).toBe('/revision');
    expect(error.message).toBe('Invalid WebSocket message at "/revision"');
  });

  it('accepts server datetime messages with and without an offset', async () => {
    const live = createStackemicClient(
      websocketArtifacts(datetimeContract.response_schema),
      { websocket: { createSocket: connect } } as any
    ).ChangesStack;
    const onError = vi.fn(),
      onMessage = vi.fn();
    const subscription = live.live_changes(
      { workspace: 'x' },
      { onError, onMessage }
    );
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].message({ type: 'ready' });
    for (const frame of datetimeContract.frames) sockets[0].message(frame);
    expect(onError).not.toHaveBeenCalled();
    expect(onMessage.mock.calls.map(([data]) => data)).toEqual(
      datetimeContract.frames.map((frame: any) => frame.data)
    );
    expect(subscription.state).toBe('open');
    subscription.dispose();
  });

  it.each([
    [{ name: 'n', created_at: 5 }, '/created_at'],
    [{ name: 'n' }, ''],
  ])(
    'keeps structural checks on datetime messages: %j',
    async (data, pointer) => {
      const live = createStackemicClient(
        websocketArtifacts(datetimeContract.response_schema),
        { websocket: { createSocket: connect } } as any
      ).ChangesStack;
      const onError = vi.fn();
      const subscription = live.live_changes({ workspace: 'x' }, { onError });
      await vi.advanceTimersByTimeAsync(0);
      sockets[0].open();
      sockets[0].message({ type: 'ready' });
      sockets[0].message({ type: 'message', data });
      expect(onError.mock.calls[0][0].pointer).toBe(pointer);
      expect(subscription.state).toBe('failed');
    }
  );

  it('keeps a property named format in message schemas', async () => {
    const live = createStackemicClient(
      websocketArtifacts({
        type: 'object',
        properties: { format: { type: 'string', format: 'date-time' } },
        required: ['format'],
      }),
      { websocket: { createSocket: connect } } as any
    ).ChangesStack;
    const onError = vi.fn(),
      onMessage = vi.fn();
    live.live_changes({ workspace: 'x' }, { onError, onMessage });
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].message({ type: 'ready' });
    sockets[0].message({ type: 'message', data: { format: 'local' } });
    sockets[0].message({ type: 'message', data: {} });
    expect(onMessage).toHaveBeenCalledWith({ format: 'local' });
    expect(onError.mock.calls[0][0].pointer).toBe('');
  });

  it('bounds retries when transport repeatedly fails', async () => {
    const subscription = stack.live_changes(
      { workspace: 'x' },
      {
        reconnect: { attempts: 1, delayMs: 1, maxDelayMs: 1 },
      }
    );
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].disconnect();
    await vi.advanceTimersByTimeAsync(2);
    sockets[1].disconnect();
    await vi.advanceTimersByTimeAsync(100);
    expect(connect).toHaveBeenCalledTimes(2);
    expect(subscription.state).toBe('failed');
  });

  it('fails when readiness never arrives', async () => {
    const subscription = stack.live_changes(
      { workspace: 'x' },
      { timeoutMs: 10, reconnect: false }
    );
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    await vi.advanceTimersByTimeAsync(11);
    expect(subscription.state).toBe('failed');
    expect(sockets[0].close).toHaveBeenCalledOnce();
  });

  it('rejects silently ignored HTTP authentication headers', () => {
    const client = createStackemicClient(websocketArtifacts(), {
      defaultHeaders: { 'X-Custom-Auth': 'secret' },
      websocket: { createSocket: connect },
    } as any);
    expect(() =>
      (client.ChangesStack as any).live_changes({ workspace: 'x' })
    ).toThrow(/headers/i);
    expect(connect).not.toHaveBeenCalled();
  });

  it('sends bearer credentials only in authentication frames and refreshes each attempt', async () => {
    const getToken = vi
      .fn()
      .mockResolvedValueOnce('first-token')
      .mockResolvedValueOnce('second-token');
    const client = createStackemicClient(websocketArtifacts(), {
      websocket: { createSocket: connect, getToken },
    } as any);
    const subscription = (client.ChangesStack as any).live_changes(
      { workspace: 'x' },
      {
        reconnect: { attempts: 1, delayMs: 1, maxDelayMs: 1 },
      }
    );
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    expect(sockets[0].send).toHaveBeenCalledWith(
      JSON.stringify({ type: 'authenticate', token: 'first-token' })
    );
    sockets[0].disconnect();
    await vi.advanceTimersByTimeAsync(2);
    sockets[1].open();
    expect(sockets[1].send).toHaveBeenCalledWith(
      JSON.stringify({ type: 'authenticate', token: 'second-token' })
    );
    expect(JSON.stringify(connect.mock.calls)).not.toContain('token');
    subscription.dispose();
  });

  it('uses existing default bearer authentication', async () => {
    const client = createStackemicClient(websocketArtifacts(), {
      defaultHeaders: { Authorization: 'Bearer configured-token' },
      websocket: { createSocket: connect },
    } as any);
    const subscription = (client.ChangesStack as any).live_changes({
      workspace: 'x',
    });
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    expect(sockets[0].send).toHaveBeenCalledWith(
      JSON.stringify({ type: 'authenticate', token: 'configured-token' })
    );
    subscription.dispose();
  });

  it('does not connect when disposed during asynchronous credential lookup', async () => {
    let resolve!: (token: string) => void;
    const client = createStackemicClient(websocketArtifacts(), {
      websocket: {
        createSocket: connect,
        getToken: () =>
          new Promise<string>((done) => {
            resolve = done;
          }),
      },
    } as any);
    const subscription = (client.ChangesStack as any).live_changes({
      workspace: 'x',
    });
    await vi.advanceTimersByTimeAsync(0);
    subscription.dispose();
    resolve('late-token');
    await vi.advanceTimersByTimeAsync(1);
    expect(connect).not.toHaveBeenCalled();
  });

  it('keeps disposal final when state and error callbacks dispose reentrantly', async () => {
    const onReady = vi.fn();
    const subscription = stack.live_changes(
      { workspace: 'x' },
      {
        onReady,
        onStateChange(state: string) {
          if (state === 'open') subscription.dispose();
        },
      }
    );
    await vi.advanceTimersByTimeAsync(0);
    sockets[0].open();
    sockets[0].message({ type: 'ready' });
    expect(subscription.state).toBe('closed');
    expect(onReady).not.toHaveBeenCalled();
  });

  it('resolves preserved child mounts without duplicating prefix', async () => {
    const child = websocketArtifacts();
    (child as any).application.id = 'child';
    (child as any).base_url = '/apps/child';
    const parent = websocketArtifacts();
    (parent as any).applications = {
      child: {
        mode: 'preserve',
        mount_path: '/apps/child',
        project_key: 'child',
        source_project_key: 'child',
        artifacts: child,
      },
    };
    const client = createStackemicClient(parent, {
      baseUrl: 'https://host.test',
      websocket: { createSocket: connect },
    } as any);
    const subscription = (client.apps as any).child.ChangesStack.live_changes({
      workspace: 'x',
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(connect.mock.calls[0][0]).toBe(
      'wss://host.test/apps/child/api/live/x'
    );
    subscription.dispose();
  });

  it.each([
    [
      { type: 'object', additionalProperties: { type: 'string' } },
      { label: 'one' },
    ],
    [{ type: 'array', items: { type: 'string' } }, ['one', 'two']],
  ])('encodes nullable structured query inputs', async (schema, filter) => {
    const artifacts = websocketArtifacts();
    const query = {
      filter: {
        anyOf: [schema, { type: 'null' }],
        'x-stackemic-query-encoding': 'json',
      },
    };
    (artifacts.endpoints['Changes.live'] as any).query_param_schemas = query;
    (
      artifacts.stacks['example:Changes'].methods.live_changes as any
    ).query_param_schemas = query;
    const client = createStackemicClient(artifacts, {
      websocket: { createSocket: connect },
    } as any);
    const subscription = (client.ChangesStack as any).live_changes({
      workspace: 'x',
      filter,
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(new URL(connect.mock.calls[0][0]).searchParams.get('filter')).toBe(
      JSON.stringify(filter)
    );
    subscription.dispose();
  });

  it('rejects ambiguous bearer defaults', () => {
    const client = createStackemicClient(websocketArtifacts(), {
      defaultHeaders: {
        Authorization: 'Bearer one',
        authorization: 'Bearer two',
      },
      websocket: { createSocket: connect },
    } as any);
    expect(() =>
      (client.ChangesStack as any).live_changes({ workspace: 'x' })
    ).toThrow(/duplicate/i);
  });

  it('validates messages without dynamic code generation under browser CSP', () => {
    vi.stubGlobal(
      'Function',
      new Proxy(Function, {
        construct() {
          throw new EvalError('CSP blocks dynamic code generation');
        },
      })
    );
    try {
      const subscription = stack.live_changes({ workspace: 'x' });
      subscription.dispose();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
