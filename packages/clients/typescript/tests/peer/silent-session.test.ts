import { describe, expect, it } from 'vitest';

import { PeerUnavailableError } from '../../src/peer/errors.js';
import { encodeFrame, FRAME_TEXT } from '../../src/peer/framing.js';
import { LightMember } from '../../src/peer/member.js';
import { RecoveringStream, withFullMember } from '../../src/peer/recovery.js';
import { MemoryMemberStore } from '../../src/peer/store.js';
import type { MemoryConnection } from './memory-transport.js';
import { ScriptedWorld } from './scripted.js';

const TIMEOUT_MS = 40;
const never = () => new Promise<never>(() => undefined);
const text = (value: string) =>
  encodeFrame(FRAME_TEXT, new TextEncoder().encode(value));

/** A member whose only full member is the admin, with short time limits. */
async function joined() {
  const world = new ScriptedWorld();
  const full = world.admin;
  full.calls.set('echo', (payload) => payload);
  const member = await LightMember.join(world.invite(), {
    transport: world.net.transport(),
    store: new MemoryMemberStore(),
    now: world.now,
    idleCheckMs: 0,
    rpcTimeoutMs: TIMEOUT_MS,
    application: world.application,
  });
  await member.call(full.nodeId, 'echo');
  const peerDials = () =>
    world.net.dials.filter((dial) => !dial.alpn.includes('join')).length;
  return { world, full, member, peerDials };
}

async function until(check: () => boolean): Promise<void> {
  const deadline = Date.now() + 5_000;
  while (!check()) {
    if (Date.now() > deadline) throw new Error('the condition did not hold');
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
}

describe('a session that stops answering', () => {
  it('is dropped after a call time-out, and the next call dials a new one', async () => {
    const { full, member, peerDials } = await joined();
    const session = await member.connect(full.nodeId);
    const closed: unknown[] = [];
    member.on('closed', (event) => closed.push(event));
    full.fallSilent();

    const failure = member.call(full.nodeId, 'echo');
    await expect(failure).rejects.toBeInstanceOf(PeerUnavailableError);
    await expect(failure).rejects.toThrow('did not answer network.call');

    expect(session.isClosed).toBe(true);
    expect(member.openSessions).toEqual([]);
    expect(await (session.connection as MemoryConnection).closed()).toEqual({
      code: 1001,
      reason: 'the peer does not answer',
    });
    expect(closed).toEqual([
      { nodeId: full.nodeId, code: 1001, reason: 'the peer does not answer' },
    ]);
    expect(await member.call(full.nodeId, 'echo', { n: 1 })).toEqual({ n: 1 });
    expect(peerDials()).toBe(2);
    await member.close();
  });

  it('is dropped after a stream open that times out', async () => {
    const { full, member } = await joined();
    full.fallSilent();
    await expect(member.openStream(full.nodeId, 'live')).rejects.toBeInstanceOf(
      PeerUnavailableError
    );
    expect(member.openSessions).toEqual([]);
    await member.close();
  });

  it('ends its other calls and its held streams when it is dropped', async () => {
    const { full, member } = await joined();
    full.routes.set('live', never);
    const session = await member.connect(full.nodeId);
    const channel = await member.openStream(full.nodeId, 'live');
    const reading = channel.receive();
    const waiting = session.request('network.members');
    // A bridge that hangs: the close never returns and the end is never reported.
    const close = session.connection.close.bind(session.connection);
    session.connection.close = never;
    session.drop('the peer does not answer');
    expect(await reading).toMatchObject({ type: 'close', code: 1006 });
    await expect(waiting).rejects.toBeInstanceOf(PeerUnavailableError);
    expect(session.holds).toBe(0);
    expect(await session.closed).toBeInstanceOf(PeerUnavailableError);
    expect(await channel.receive()).toMatchObject({ type: 'close' });
    session.connection.close = close;
    await member.close();
  });

  it('is probed once for calls that time out together', async () => {
    const { full, member, peerDials } = await joined();
    const session = await member.connect(full.nodeId);
    const { streams } = session.connection as MemoryConnection;
    full.fallSilent();
    const before = streams.length;
    const calls = await Promise.allSettled([
      member.call(full.nodeId, 'echo'),
      member.call(full.nodeId, 'echo'),
    ]);
    expect(calls.map((call) => call.status)).toEqual(['rejected', 'rejected']);
    expect(streams.length - before).toBe(3);
    expect(peerDials()).toBe(1);
    await member.close();
  });

  it('serves withFullMember again on the same node through a new session', async () => {
    const { full, member, peerDials } = await joined();
    full.fallSilent();
    const used: string[] = [];
    const value = await withFullMember(
      member,
      (nodeId) => {
        used.push(nodeId);
        return member.call(nodeId, 'echo', { n: 2 });
      },
      { accepts: () => true }
    );
    expect(value).toEqual({ n: 2 });
    expect(used).toEqual([full.nodeId, full.nodeId]);
    expect(peerDials()).toBe(2);
    await member.close();
  });

  it('reopens a RecoveringStream that it held', async () => {
    const { full, member } = await joined();
    let opened = 0;
    full.routes.set('live', async (stream) => {
      opened += 1;
      await stream.send(text(`open ${opened}`));
      await never();
    });
    const got: unknown[] = [];
    const stream = new RecoveringStream({
      open: () => member.openStream(full.nodeId, 'live'),
      message: (message) => void got.push(message.data),
      minDelayMs: 1,
      maxDelayMs: 4,
    });
    await until(() => got.length === 1);
    full.fallSilent();
    await expect(member.call(full.nodeId, 'echo')).rejects.toBeInstanceOf(
      PeerUnavailableError
    );
    await until(() => got.length === 2);
    expect(got).toEqual(['open 1', 'open 2']);
    await stream.close();
    await member.close();
  });
});

describe('a slow call on a session that answers', () => {
  it('fails alone: the session and its streams stay open', async () => {
    const { full, member, peerDials } = await joined();
    full.routes.set('live', never);
    full.calls.set('slow', never);
    const session = await member.connect(full.nodeId);
    const channel = await member.openStream(full.nodeId, 'live');
    const { streams } = session.connection as MemoryConnection;
    const before = streams.length;

    await expect(member.call(full.nodeId, 'slow')).rejects.toBeInstanceOf(
      PeerUnavailableError
    );

    expect(session.isClosed).toBe(false);
    expect(channel.closed).toBe(false);
    expect(await member.call(full.nodeId, 'echo', { n: 3 })).toEqual({ n: 3 });
    expect(peerDials()).toBe(1);
    // The request stream is ended in both directions.
    expect(streams[before].resetWith).toBe(1001);
    expect(streams[before].peerStream?.stoppedWith).toBe(1001);
    await member.close();
  });

  it('runs once in withFullMember: nothing repeats it on a session that works', async () => {
    const { full, member } = await joined();
    let runs = 0;
    full.calls.set('slow', () => {
      runs += 1;
      return never();
    });
    await expect(
      withFullMember(member, (nodeId) => member.call(nodeId, 'slow'))
    ).rejects.toBeInstanceOf(PeerUnavailableError);
    expect(runs).toBe(1);
    await member.close();
  });

  it('ends a stream that the connection opens after the time-out', async () => {
    const { full, member } = await joined();
    const session = await member.connect(full.nodeId);
    const { connection } = session;
    const { streams } = connection as MemoryConnection;
    const open = connection.openStream.bind(connection);
    let late = true;
    connection.openStream = async () => {
      if (late) {
        late = false;
        await new Promise((resolve) => setTimeout(resolve, TIMEOUT_MS * 2));
        const stream = await open();
        return stream;
      }
      return open();
    };
    const before = streams.length;
    await expect(member.call(full.nodeId, 'echo')).rejects.toBeInstanceOf(
      PeerUnavailableError
    );
    expect(session.isClosed).toBe(false);
    await until(() => streams.length === before + 2);
    await until(() => streams[before + 1].resetWith === 1001);
    await member.close();
  });
});

describe('a hello that times out', () => {
  it('closes the connection', async () => {
    const { world, full, member } = await joined();
    const other = world.addMember();
    await member.refreshMembers(full.nodeId);
    other.ops.set('network.hello', never);
    // @ts-expect-error The options are private; the hello limit is 5 s otherwise.
    member.options.helloTimeoutMs = 20;
    await expect(member.connect(other.nodeId)).rejects.toThrow('hello in time');
    expect(other.sessions[0].connection.closeInfo).toEqual({
      code: 1002,
      reason: 'hello failed',
    });
    await member.close();
  });
});
