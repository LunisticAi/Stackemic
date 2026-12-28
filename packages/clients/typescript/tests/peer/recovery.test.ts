import { describe, expect, it } from 'vitest';

import type { PeerChannel } from '../../src/peer/channel.js';
import {
  PeerCallError,
  PeerRevokedError,
  PeerStreamClosedError,
  PeerStreamLimitError,
  PeerUnavailableError,
} from '../../src/peer/errors.js';
import {
  encodeCloseFrame,
  encodeFrame,
  FRAME_TEXT,
} from '../../src/peer/framing.js';
import { LightMember } from '../../src/peer/member.js';
import {
  backoffDelay,
  isRetryable,
  RecoveringStream,
  retry,
  recoversOn,
  withFullMember,
  type StreamState,
} from '../../src/peer/recovery.js';
import { MemoryMemberStore } from '../../src/peer/store.js';
import { ScriptedWorld, type RouteHandler } from './scripted.js';

const QUICK = { minDelayMs: 1, maxDelayMs: 4 };
const text = (value: string) =>
  encodeFrame(FRAME_TEXT, new TextEncoder().encode(value));

async function joined() {
  const world = new ScriptedWorld();
  const full = world.addMember();
  const member = await LightMember.join(world.invite(), {
    transport: world.net.transport(),
    store: new MemoryMemberStore(),
    now: world.now,
    idleCheckMs: 0,
    application: world.application,
  });
  return { world, full, member };
}

async function until(check: () => boolean): Promise<void> {
  const deadline = Date.now() + 5_000;
  while (!check()) {
    if (Date.now() > deadline) throw new Error('the condition did not hold');
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
}

describe('retry', () => {
  it('runs again after a retryable error and gives the result', async () => {
    const errors = [
      new PeerStreamLimitError(),
      new PeerUnavailableError(),
      new PeerStreamClosedError(1013, 'try again'),
    ];
    let runs = 0;
    const value = await retry(async () => {
      runs += 1;
      const error = errors.shift();
      if (error) throw error;
      return 'done';
    }, QUICK);
    expect([value, runs]).toEqual(['done', 4]);
  });

  it('gives another error at once and the last error after the attempts', async () => {
    let runs = 0;
    const failing = (error: Error) => async () => {
      runs += 1;
      throw error;
    };
    await expect(
      retry(failing(new PeerCallError('route_not_found', 'no', 404)), QUICK)
    ).rejects.toMatchObject({ code: 'route_not_found' });
    expect(runs).toBe(1);
    await expect(
      retry(failing(new PeerStreamLimitError()), { ...QUICK, attempts: 3 })
    ).rejects.toBeInstanceOf(PeerStreamLimitError);
    expect(runs).toBe(4);
  });

  it('stops waiting when the signal aborts', async () => {
    const stop = new AbortController();
    const waiting = retry(
      async () => {
        throw new PeerUnavailableError('away');
      },
      { minDelayMs: 60_000, maxDelayMs: 60_000, signal: stop.signal }
    );
    setTimeout(() => stop.abort(), 5);
    await expect(waiting).rejects.toThrow('away');
  });

  it('doubles the delay up to the limit, with a random half', () => {
    const least = { minDelayMs: 100, maxDelayMs: 1_000, random: () => 0 };
    const most = { ...least, random: () => 1 };
    expect([1, 2, 3, 9].map((n) => backoffDelay(n, least))).toEqual([
      50, 100, 200, 500,
    ]);
    expect([1, 2, 3, 9].map((n) => backoffDelay(n, most))).toEqual([
      100, 200, 400, 1_000,
    ]);
  });

  it('knows which stream closes can recover', () => {
    const codes = [1001, 1006, 1011, 1013, 4000, 4002];
    expect(
      codes.every((code) => isRetryable(new PeerStreamClosedError(code)))
    ).toBe(true);
    expect(
      [1000, 1002, 1008, 4001, 4003, 4004].some((code) =>
        isRetryable(new PeerStreamClosedError(code))
      )
    ).toBe(false);
  });
});

describe('withFullMember', () => {
  it('stays on the member with an open session', async () => {
    const { full, member } = await joined();
    await member.connect(full.nodeId);
    const used: string[] = [];
    for (let run = 0; run < 3; run += 1) {
      await withFullMember(member, async (nodeId) => used.push(nodeId));
    }
    expect(used).toEqual([full.nodeId, full.nodeId, full.nodeId]);
    await member.close();
  });

  it('goes to the next member when one is away', async () => {
    const { world, full, member } = await joined();
    world.admin.calls.set('echo', (payload) => payload);
    await member.connect(full.nodeId);
    world.net.stopServing(full.nodeId);
    await full.closeAll(1001, 'stopped');
    await new Promise((resolve) => setTimeout(resolve, 5));
    const used: string[] = [];
    const value = await withFullMember(member, (nodeId) => {
      used.push(nodeId);
      return member.call(nodeId, 'echo', { n: 1 });
    });
    expect(value).toEqual({ n: 1 });
    expect(used.at(-1)).toBe(world.admin.nodeId);
    await member.close();
  });

  it('uses only the members that the caller accepts', async () => {
    const { world, full, member } = await joined();
    const used: string[] = [];
    await withFullMember(member, async (nodeId) => used.push(nodeId), {
      accepts: (entry) => entry.nodeId !== world.admin.nodeId,
    });
    expect(used).toEqual([full.nodeId]);
    await expect(
      withFullMember(member, async () => 1, { accepts: () => false })
    ).rejects.toBeInstanceOf(PeerUnavailableError);
    await member.close();
  });

  it('reads the member list again when every known member is away', async () => {
    const { world, full, member } = await joined();
    const late = world.addMember();
    late.calls.set('echo', (payload) => payload);
    const accepts = (entry: { nodeId: string }) =>
      entry.nodeId !== world.admin.nodeId;
    world.net.stopServing(full.nodeId);
    expect(
      await withFullMember(
        member,
        (nodeId) => member.call(nodeId, 'echo', { n: 2 }),
        { accepts }
      )
    ).toEqual({ n: 2 });
    await member.close();
  });

  it('does not hide an error of the action', async () => {
    const { member } = await joined();
    let runs = 0;
    await expect(
      withFullMember(member, async () => {
        runs += 1;
        throw new PeerCallError('validation_error', 'bad input', 422);
      })
    ).rejects.toMatchObject({ code: 'validation_error' });
    expect(runs).toBe(1);
    await member.close();
  });

  it('stops when this member is revoked', async () => {
    const { world, full, member } = await joined();
    for (const node of [world.admin, full]) {
      node.ops.set('network.hello', () => {
        throw new PeerRevokedError('certificate is revoked');
      });
    }
    let runs = 0;
    await expect(
      withFullMember(member, (nodeId) => {
        runs += 1;
        return member.call(nodeId, 'echo');
      })
    ).rejects.toBeInstanceOf(PeerRevokedError);
    expect(runs).toBe(1);
    await member.close();
  });
});

describe('RecoveringStream', () => {
  /** A route that sends the number of the open, then waits. */
  function counting(): { route: RouteHandler; opened: () => number } {
    let opened = 0;
    return {
      route: async (stream) => {
        opened += 1;
        await stream.send(text(`open ${opened}`));
        await new Promise(() => undefined);
      },
      opened: () => opened,
    };
  }

  it('opens again after a lost connection and reports each state', async () => {
    const { full, member } = await joined();
    const { route } = counting();
    full.routes.set('live', route);
    const seen: string[] = [];
    const states: StreamState[] = [];
    let starts = 0;
    const stream = new RecoveringStream({
      ...QUICK,
      open: () => member.openStream(full.nodeId, 'live'),
      start: () => void (starts += 1),
      message: (message) => void seen.push(String(message.data)),
      state: (state) => states.push(state),
    });
    await until(() => seen.length === 1);
    expect(stream.channel).not.toBeNull();
    await full.closeAll(1001, 'restart');
    await until(() => seen.length === 2);
    await stream.close();
    expect(seen).toEqual(['open 1', 'open 2']);
    expect(starts).toBe(2);
    expect(states).toEqual(['open', 'waiting', 'connecting', 'open', 'ended']);
    expect(await stream.ended).toEqual({ code: 1000, reason: '', error: null });
    expect(stream.channel).toBeNull();
    await member.close();
  });

  it('ends after a normal close and after a refusal', async () => {
    const { full, member } = await joined();
    let opens = 0;
    full.routes.set('short', async (stream) => {
      opens += 1;
      await stream.send(encodeCloseFrame(1000, 'done'));
      await stream.finish();
    });
    full.routes.set('hidden', async () => undefined);
    full.refuseRoutes.set('hidden', 403);
    const watch = (route: string) =>
      new RecoveringStream({
        ...QUICK,
        open: () => member.openStream(full.nodeId, route),
        message: () => undefined,
      });
    expect(await watch('short').ended).toEqual({
      code: 1000,
      reason: 'done',
      error: null,
    });
    expect(opens).toBe(1);
    const refused = await watch('hidden').ended;
    expect(refused.code).toBe(1008);
    expect(refused.error).toBeInstanceOf(PeerStreamClosedError);
    await member.close();
  });

  it('waits for a free stream when the limit is reached', async () => {
    const { full, member } = await joined();
    const { route } = counting();
    full.routes.set('live', route);
    full.refuseRoutes.set('live', 429);
    full.refuseCodes.set('live', 'stream_limit');
    const states: StreamState[] = [];
    const stream = new RecoveringStream({
      ...QUICK,
      open: () => member.openStream(full.nodeId, 'live'),
      message: () => undefined,
      state: (state) => states.push(state),
    });
    await until(() => states.filter((state) => state === 'waiting').length > 1);
    full.refuseRoutes.delete('live');
    await until(() => stream.state === 'open');
    await stream.close();
    await member.close();
  });

  it('ends when this member is revoked', async () => {
    const { full, member } = await joined();
    const { route, opened } = counting();
    full.routes.set('live', route);
    const stream = new RecoveringStream({
      ...QUICK,
      open: () => member.openStream(full.nodeId, 'live'),
      message: () => undefined,
    });
    await until(() => stream.state === 'open');
    full.ops.set('network.hello', () => {
      throw new PeerRevokedError('certificate is revoked');
    });
    await full.closeAll(4001, 'revoked');
    const end = await stream.ended;
    expect(end.error).toBeInstanceOf(PeerRevokedError);
    expect(member.isRevoked).toBe(true);
    expect(opened()).toBe(1);
    await member.close();
  });

  it('moves to another full member when the admin revokes the one that serves it', async () => {
    const { world, full, member } = await joined();
    const { route } = counting();
    full.routes.set('live', route);
    world.admin.routes.set('live', route);
    await member.connect(full.nodeId);
    const used: string[] = [];
    const stream = new RecoveringStream({
      ...QUICK,
      open: () =>
        withFullMember(member, async (nodeId) => {
          const channel = await member.openStream(nodeId, 'live');
          used.push(nodeId);
          return channel;
        }),
      message: () => undefined,
      recovers: recoversOn(member),
    });
    await until(() => stream.state === 'open');
    world.revoked.push(full.nodeId);
    await member.refreshRevocations();
    await until(() => used.length === 2 && stream.state === 'open');
    expect(used).toEqual([full.nodeId, world.admin.nodeId]);

    // A revoked light member has no other full member to go to.
    world.revoked.push(member.nodeId);
    world.admin.ops.set('network.hello', () => {
      throw new PeerRevokedError('certificate is revoked');
    });
    await world.admin.closeAll(4001, 'revoked');
    expect((await stream.ended).error).toBeInstanceOf(PeerRevokedError);
    await member.close();
  });

  it('wake opens a waiting stream now, and close ends a waiting stream', async () => {
    const { full, member } = await joined();
    const { route } = counting();
    const slow = { minDelayMs: 60_000, maxDelayMs: 60_000 };
    let away = true;
    full.routes.set('live', route);
    const open = async (): Promise<PeerChannel> => {
      if (away) throw new PeerUnavailableError('away');
      return member.openStream(full.nodeId, 'live');
    };
    const stream = new RecoveringStream({
      ...slow,
      open,
      message: () => undefined,
    });
    await until(() => stream.state === 'waiting');
    away = false;
    stream.wake();
    await until(() => stream.state === 'open');
    await stream.close();

    away = true;
    const other = new RecoveringStream({
      ...slow,
      open,
      message: () => undefined,
    });
    await until(() => other.state === 'waiting');
    await other.close(1000, 'left');
    expect(await other.ended).toEqual({
      code: 1000,
      reason: 'left',
      error: null,
    });
    await member.close();
  });

  it('restart leaves a silent channel and opens a new one now', async () => {
    const { full, member } = await joined();
    const { route, opened } = counting();
    full.routes.set('live', route);
    const seen: string[] = [];
    let hang = false;
    let hung = 0;
    const stream = new RecoveringStream({
      minDelayMs: 60_000,
      maxDelayMs: 60_000,
      open: () => {
        if (!hang) return member.openStream(full.nodeId, 'live');
        hung += 1;
        return new Promise<PeerChannel>(() => undefined);
      },
      message: (message) => void seen.push(String(message.data)),
    });
    await until(() => seen.length === 1);
    stream.restart();
    await until(() => seen.length === 2);
    // An open that never answers does not hold the next restart.
    hang = true;
    stream.restart();
    await until(() => hung === 1);
    hang = false;
    stream.restart();
    await until(() => seen.length === 3);
    expect(opened()).toBe(3);
    await stream.close();
    stream.restart();
    expect(stream.state).toBe('ended');
    await member.close();
  });

  it('close does not wait for an open that never answers', async () => {
    const stream = new RecoveringStream({
      open: () => new Promise<PeerChannel>(() => undefined),
      message: () => undefined,
    });
    await stream.close(1000, 'left');
    expect((await stream.ended).reason).toBe('left');
  });

  it('ends with the error of a message handler', async () => {
    const { full, member } = await joined();
    const { route, opened } = counting();
    full.routes.set('live', route);
    const stream = new RecoveringStream({
      ...QUICK,
      open: () => member.openStream(full.nodeId, 'live'),
      message: () => {
        throw new Error('bad frame');
      },
    });
    expect((await stream.ended).error?.message).toBe('bad frame');
    expect(opened()).toBe(1);
    await member.close();
  });
});
