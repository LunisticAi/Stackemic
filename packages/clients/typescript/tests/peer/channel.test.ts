import { describe, expect, it } from 'vitest';

import { PeerChannel } from '../../src/peer/channel.js';
import type { PeerStream } from '../../src/peer/transport.js';

const never = <T>(): Promise<T> => new Promise<T>(() => undefined);

/** A transport whose native calls hold a lock: nothing ends while a read waits. */
function lockedStream(calls: string[]): PeerStream {
  return {
    send: async () => undefined,
    read: () => never(),
    readExact: () => never(),
    finish: async () => undefined,
    reset: (code) => {
      calls.push(`reset ${code}`);
      return never();
    },
    stop: (code) => {
      calls.push(`stop ${code}`);
      return never();
    },
  };
}

describe('PeerChannel.abort', () => {
  it('ends the channel and a waiting receive when the transport does not answer', async () => {
    const calls: string[] = [];
    let closes = 0;
    const channel = new PeerChannel(lockedStream(calls), {
      maxBytes: 1024,
      onClose: () => {
        closes += 1;
      },
    });
    const waiting = channel.receive();
    await channel.abort(4005);
    expect(await waiting).toEqual({
      type: 'close',
      code: 4005,
      reason: 'aborted',
    });
    expect(calls).toEqual(['reset 4005', 'stop 4005']);
    expect(channel.closed).toBe(true);
    await channel.abort(1001);
    expect(channel.closeCode).toBe(4005);
    expect(closes).toBe(1);
  });
});
