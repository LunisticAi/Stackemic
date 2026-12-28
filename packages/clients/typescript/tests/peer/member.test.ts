import { describe, expect, it } from 'vitest';

import {
  CertificateExpiredError,
  CertificateSupersededError,
  PeerCallError,
  PeerRevokedError,
  PeerUnauthorizedError,
  PeerUnavailableError,
  ProtocolError,
} from '../../src/peer/errors.js';
import {
  encodeCloseFrame,
  encodeFrame,
  FRAME_TEXT,
} from '../../src/peer/framing.js';
import { LightMember } from '../../src/peer/member.js';
import { MemoryMemberStore } from '../../src/peer/store.js';
import { ScriptedWorld } from './scripted.js';

function setup(ttlMs = 60_000) {
  const world = new ScriptedWorld();
  const full = world.addMember();
  full.calls.set('echo', (payload) => payload);
  const store = new MemoryMemberStore();
  const options = {
    transport: world.net.transport(),
    store,
    now: world.now,
    idleCheckMs: 0,
  };
  const join = () =>
    LightMember.join(world.invite({ ttlMs }), {
      ...options,
      application: world.application,
    });
  return { world, full, store, options, join };
}

describe('join', () => {
  it('joins with a ticket and keeps the state in the store', async () => {
    const { world, full, store, join } = setup();
    const member = await join();
    const state = await store.load();
    expect(state?.nodeId).toBe(member.nodeId);
    expect(state?.networkId).toBe(world.networkId);
    expect(state?.adminId).toBe(world.admin.nodeId);
    expect(state?.adminAddress).toEqual(world.admin.address);
    expect(state?.secretKey).toHaveLength(32);
    expect(member.certificate.permissions).toEqual(['peer.use']);
    expect(member.certificate.node).toBe(member.nodeId);
    expect(member.members.map((entry) => entry.nodeId).sort()).toEqual(
      [world.admin.nodeId, full.nodeId].sort()
    );
    expect(world.net.dials.map((dial) => dial.alpn)).toEqual([
      'stackemic/join/2',
    ]);
    await member.close();
  });

  it('refuses a used or unknown ticket', async () => {
    const { world, options } = setup();
    const ticket = world.invite();
    const first = await LightMember.join(ticket, {
      ...options,
      application: 'app',
    });
    await expect(
      LightMember.join(ticket, { ...options, application: 'app' })
    ).rejects.toThrow(/invalid, used, or expired/);
    await expect(
      LightMember.join('stkn1.AAAA', { ...options, application: 'app' })
    ).rejects.toBeInstanceOf(ProtocolError);
    await first.close();
  });

  it('refuses an answer that names another admin or network', async () => {
    const { world, options } = setup();
    const answer = world.admin.ops.get('join.request');
    world.admin.ops.set('join.request', async (body, session) => ({
      ...(await (answer as NonNullable<typeof answer>)(body, session)),
      admin_id: 'f'.repeat(64),
    }));
    await expect(
      LightMember.join(world.invite(), { ...options, application: 'app' })
    ).rejects.toThrow(/admin other than the invite/);
    world.admin.ops.set('join.request', async (body, session) => ({
      ...(await (answer as NonNullable<typeof answer>)(body, session)),
      network_public: 'e'.repeat(64),
    }));
    await expect(
      LightMember.join(world.invite(), { ...options, application: 'app' })
    ).rejects.toThrow(/does not match the invite/);
  });
});

describe('labels', () => {
  it('sends the labels of the options in the hello of join and open', async () => {
    const { world, full, options } = setup();
    const labelled = { ...options, labels: ['name.phone'] };
    const member = await LightMember.join(world.invite(), {
      ...labelled,
      application: world.application,
    });
    await member.call(full.nodeId, 'echo', {});
    await member.close();
    const again = await LightMember.open(labelled);
    await again.call(full.nodeId, 'echo', {});
    await again.close();
    expect(full.hellos.map((hello) => hello.labels)).toEqual([
      ['name.phone'],
      ['name.phone'],
    ]);
  });

  it.each([
    ['the labels of the invite', undefined, ['name.phone']],
    ['the labels of the options', ['name.other'], ['name.other']],
    ['no label for an empty list', [], []],
  ])('join and open send %s', async (_name, labels, sent) => {
    const { world, full, options } = setup();
    const chosen = { ...options, labels };
    const member = await LightMember.join(
      world.invite({ labels: ['name.phone'] }),
      { ...chosen, application: world.application }
    );
    await member.call(full.nodeId, 'echo', {});
    await member.close();
    const again = await LightMember.open(chosen);
    await again.call(full.nodeId, 'echo', {});
    await again.close();
    expect(full.hellos.map((hello) => hello.labels)).toEqual([sent, sent]);
  });

  it.each([undefined, 'name.phone', [1]])(
    'refuses a join answer with the labels %j',
    async (labels) => {
      const { world, options } = setup();
      const answer = world.admin.ops.get('join.request');
      world.admin.ops.set('join.request', async (body, session) => ({
        ...(await (answer as NonNullable<typeof answer>)(body, session)),
        labels: labels as never,
      }));
      await expect(
        LightMember.join(world.invite(), { ...options, application: 'app' })
      ).rejects.toThrow(/join answer is malformed/);
    }
  );
});

describe('open', () => {
  it('opens the stored member and refuses an empty store or an expired certificate', async () => {
    const { world, options, join } = setup(5_000);
    await expect(LightMember.open(options)).rejects.toMatchObject({
      code: 'not_joined',
    });
    const joined = await join();
    await joined.close();
    const again = await LightMember.open(options);
    expect(again.nodeId).toBe(joined.nodeId);
    await again.close();
    world.offsetMs += 6_000;
    await expect(LightMember.open(options)).rejects.toBeInstanceOf(
      CertificateExpiredError
    );
  });
});

describe('calls and streams', () => {
  it('calls a route on a full member and the admin', async () => {
    const { world, full, join } = setup();
    world.admin.calls.set('who', () => ({ node: world.admin.nodeId }));
    const member = await join();
    expect(await member.call(full.nodeId, 'echo', { a: 1 })).toEqual({ a: 1 });
    expect(await member.call(world.admin.nodeId, 'who')).toEqual({
      node: world.admin.nodeId,
    });
    expect(member.openSessions.sort()).toEqual(
      [full.nodeId, world.admin.nodeId].sort()
    );
    await expect(member.call(full.nodeId, 'missing')).rejects.toMatchObject({
      code: 'route_not_found',
      status: 404,
    });
    await member.close();
  });

  it('shares one session between concurrent calls', async () => {
    const { world, full, join } = setup();
    const member = await join();
    await Promise.all([
      member.call(full.nodeId, 'echo'),
      member.call(full.nodeId, 'echo'),
    ]);
    expect(
      world.net.dials.filter((dial) => dial.nodeId === full.nodeId)
    ).toHaveLength(1);
    await member.close();
  });

  it('opens a route stream', async () => {
    const { full, join } = setup();
    full.routes.set('events', async (stream) => {
      await stream.send(
        encodeFrame(FRAME_TEXT, new TextEncoder().encode('tick'))
      );
      await stream.send(encodeCloseFrame(1000, 'done'));
      await stream.finish();
    });
    const member = await join();
    const channel = await member.openStream(full.nodeId, 'events', {});
    const seen = [];
    for await (const message of channel) {
      seen.push(message);
    }
    expect(seen).toEqual([
      { type: 'text', data: 'tick' },
      { type: 'close', code: 1000, reason: 'done' },
    ]);
    await member.close();
  });

  it('refuses an unknown member and a bad node ID', async () => {
    const { join } = setup();
    const member = await join();
    await expect(member.connect('a'.repeat(64))).rejects.toBeInstanceOf(
      PeerUnavailableError
    );
    await expect(member.connect('nope')).rejects.toBeInstanceOf(ProtocolError);
    await member.close();
    await expect(member.connect('a'.repeat(64))).rejects.toThrow(/closed/);
  });

  it('never accepts a connection: it binds with no ALPN to serve', async () => {
    const { world, join } = setup();
    const member = await join();
    expect(world.net.clients).toContain(member.nodeId);
    await member.close();
  });
});

describe('members and revocations', () => {
  it('refreshes the members from a full member', async () => {
    const { world, full, join } = setup();
    const member = await join();
    const extra = world.addMember();
    const list = await member.refreshMembers(full.nodeId);
    expect(list.map((entry) => entry.nodeId).sort()).toEqual(
      [world.admin.nodeId, full.nodeId, extra.nodeId].sort()
    );
    expect(list.every((entry) => entry.nodeId !== member.nodeId)).toBe(true);
    expect(list[0].permissions).toEqual(['peer.use']);
    expect(
      await member.call(extra.nodeId, 'missing').catch((error) => error.code)
    ).toBe('route_not_found');
    await member.close();
  });

  it('reads the revocations of the admin on connect and closes the sessions that it names', async () => {
    const { world, full, join } = setup();
    const member = await join();
    await member.connect(full.nodeId);
    const closes: unknown[] = [];
    member.on('closed', (event) => closes.push(event));
    world.revoked.push(full.nodeId);
    expect(await member.refreshRevocations()).toEqual([full.nodeId]);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(member.openSessions).toEqual([world.admin.nodeId]);
    expect(closes).toEqual([
      { nodeId: full.nodeId, code: 4001, reason: 'revoked' },
    ]);
    const dials = world.net.dials.length;
    await expect(member.connect(full.nodeId)).rejects.toBeInstanceOf(
      PeerRevokedError
    );
    expect(world.net.dials.length).toBe(dials);
    expect(member.members.map((entry) => entry.nodeId)).not.toContain(
      full.nodeId
    );
    await member.close();
  });

  it('reads the revocations when it connects to the admin', async () => {
    const { world, full, store, join } = setup();
    world.revoked.push(full.nodeId);
    const member = await join();
    await member.connect(world.admin.nodeId);
    expect(member.revokedNodes).toEqual([full.nodeId]);
    expect((await store.load())?.revoked).toEqual([full.nodeId]);
    await member.close();
  });
});

describe('revocation check', () => {
  const pause = () => new Promise((resolve) => setTimeout(resolve, 40));

  it('drops a revoked full member that keeps its session open', async () => {
    const { world, full, options } = setup(3_600_000);
    const member = await LightMember.join(world.invite({ ttlMs: 3_600_000 }), {
      ...options,
      application: world.application,
      idleCheckMs: 5,
    });
    await member.connect(world.admin.nodeId);
    const session = await member.connect(full.nodeId);
    session.holds = 1; // An open stream.
    world.revoked.push(full.nodeId);
    await pause();
    expect(member.openSessions).toContain(full.nodeId);
    world.offsetMs += 60_000;
    await pause();
    expect(member.openSessions).not.toContain(full.nodeId);
    expect(member.isRevoked).toBe(false);
    await member.close();
  });

  it('does not dial the admin for nothing', async () => {
    const { world, options } = setup(3_600_000);
    const member = await LightMember.join(world.invite({ ttlMs: 3_600_000 }), {
      ...options,
      application: world.application,
      idleCheckMs: 5,
    });
    const dials = world.net.dials.length;
    world.offsetMs += 120_000;
    await pause();
    expect(world.net.dials.length).toBe(dials);
    await member.close();
  });
});

describe('renewal', () => {
  it('renews at a quarter of the lifetime and keeps the new certificate', async () => {
    const { world, store, join } = setup(4_000);
    world.renewTtlMs = 4_000;
    const member = await join();
    const first = member.certificate;
    expect(await member.renewIfDue()).toBeNull();
    world.offsetMs += 2_900;
    expect(await member.renewIfDue()).toBeNull();
    world.offsetMs += 200;
    const renewed = await member.renewIfDue();
    expect(renewed).not.toBeNull();
    expect((renewed?.expiresAtMs ?? 0) > first.expiresAtMs).toBe(true);
    expect(member.certificate.expiresAtMs).toBe(renewed?.expiresAtMs);
    expect(
      JSON.parse((await store.load())?.certificate ?? '{}').body.expires_at_ms
    ).toBe(renewed?.expiresAtMs);
    await member.close();
  });

  it('refuses to renew an expired certificate', async () => {
    const { world, join } = setup(1_000);
    const member = await join();
    world.offsetMs += 2_000;
    await expect(member.renewIfDue()).rejects.toBeInstanceOf(
      CertificateExpiredError
    );
    await expect(member.connect(world.admin.nodeId)).rejects.toBeInstanceOf(
      CertificateExpiredError
    );
    await member.close();
  });
});

describe('a role change', () => {
  it('renews and repeats a call that the admin refuses', async () => {
    const { world, store, join } = setup();
    let runs = 0;
    world.admin.calls.set('count', () => (runs += 1));
    const member = await join();
    await member.call(world.admin.nodeId, 'count');
    const first = member.certificate;
    world.changeRoles(member.nodeId);
    expect(await member.call(world.admin.nodeId, 'count')).toBe(2);
    expect(world.renewals).toBe(1);
    expect(member.certificate.issuedAtMs).toBeGreaterThan(first.issuedAtMs);
    expect((await store.load())?.certificate).toContain(
      member.certificate.serial
    );
    await member.close();
  });

  it('renews when it opens a new session with the admin', async () => {
    const { world, options, join } = setup();
    world.admin.calls.set('echo', (payload) => payload);
    const member = await join();
    await member.close();
    world.changeRoles(member.nodeId);
    const again = await LightMember.open(options);
    expect(await again.call(world.admin.nodeId, 'echo', { n: 1 })).toEqual({
      n: 1,
    });
    expect(world.renewals).toBe(1);
    await again.close();
  });

  it('renews when a full member refuses the hello', async () => {
    const { world, full, join } = setup();
    const member = await join();
    await member.call(full.nodeId, 'echo', { n: 1 });
    world.changeRoles(member.nodeId);
    const closed = new Promise((done) => member.on('closed', done));
    await full.closeAll(4002, 'superseded');
    expect(await closed).toMatchObject({ nodeId: full.nodeId, code: 4002 });
    expect(await member.call(full.nodeId, 'echo', { n: 2 })).toEqual({ n: 2 });
    expect(world.renewals).toBe(1);
    await member.close();
  });

  it('renews for a stream, the members, and the revocations', async () => {
    const { world, join } = setup();
    world.admin.routes.set(
      'hold',
      async () => new Promise<void>(() => undefined)
    );
    const member = await join();
    await member.connect(world.admin.nodeId);
    world.changeRoles(member.nodeId);
    expect(
      (await member.openStream(world.admin.nodeId, 'hold')).closeCode
    ).toBeNull();
    world.changeRoles(member.nodeId);
    expect(await member.refreshMembers()).toHaveLength(2);
    world.changeRoles(member.nodeId);
    expect(await member.refreshRevocations()).toEqual([]);
    expect(world.renewals).toBe(3);
    await member.close();
  });

  it('shares one renewal between the calls that are refused together', async () => {
    const { world, full, join } = setup();
    world.admin.calls.set('echo', (payload) => payload);
    const member = await join();
    await member.connect(world.admin.nodeId);
    world.changeRoles(member.nodeId);
    const answers = await Promise.all([
      member.call(world.admin.nodeId, 'echo', { n: 1 }),
      member.call(world.admin.nodeId, 'echo', { n: 2 }),
      member.call(full.nodeId, 'echo', { n: 3 }),
    ]);
    expect(answers).toEqual([{ n: 1 }, { n: 2 }, { n: 3 }]);
    expect(world.renewals).toBe(1);
    await member.close();
  });

  it('does not repeat a call that ran when the full member closed the session', async () => {
    const { world, full, join } = setup();
    let runs = 0;
    full.ops.set('network.call', async () => {
      runs += 1;
      await full.closeAll(4002, 'superseded');
      return { data: runs };
    });
    const member = await join();
    await expect(member.call(full.nodeId, 'once')).rejects.toBeInstanceOf(
      CertificateSupersededError
    );
    expect(runs).toBe(1);
    await member.close();
  });

  it('gives the refusal to the caller when the new certificate is refused too', async () => {
    const { world, join } = setup();
    const member = await join();
    await member.connect(world.admin.nodeId);
    world.cutoffs.set(member.nodeId, world.now() + 3_600_000);
    await expect(
      member.call(world.admin.nodeId, 'echo')
    ).rejects.toBeInstanceOf(CertificateSupersededError);
    expect(world.renewals).toBe(1);
    await member.close();
  });
});

describe('idle sessions', () => {
  it('closes a session that nobody used and keeps one that holds a stream', async () => {
    const { world, full, join } = setup();
    full.routes.set('hold', async () => new Promise<void>(() => undefined));
    const member = await join();
    await member.call(full.nodeId, 'echo');
    await member.call(world.admin.nodeId, 'who').catch(() => undefined);
    const channel = await member
      .openStream(world.admin.nodeId, 'missing')
      .catch(() => null);
    expect(channel).toBeNull();
    world.admin.routes.set(
      'hold',
      async () => new Promise<void>(() => undefined)
    );
    const held = await member.openStream(world.admin.nodeId, 'hold');
    world.offsetMs += 61_000;
    const closed = await member.sweepIdle();
    expect(closed).toEqual([full.nodeId]);
    const server = full.sessions[0].connection;
    expect(await server.closed()).toEqual({ code: 4000, reason: 'idle' });
    expect(member.openSessions).toEqual([world.admin.nodeId]);
    await held.abort();
    await member.close();
  });
});

describe('connected event', () => {
  it('names each new session', async () => {
    const { full, join } = setup();
    const member = await join();
    const connected: unknown[] = [];
    member.on('connected', (event) => connected.push(event));
    await member.call(full.nodeId, 'echo');
    await member.call(full.nodeId, 'echo');
    expect(connected).toEqual([{ nodeId: full.nodeId }]);
    await full.closeAll(1001, 'restart');
    await new Promise((resolve) => setTimeout(resolve, 10));
    await member.call(full.nodeId, 'echo');
    expect(connected).toHaveLength(2);
    await member.close();
  });
});

describe('revoked event', () => {
  it('does not fire when the member drops a revoked full member', async () => {
    const { world, full, join } = setup();
    const member = await join();
    await member.connect(full.nodeId);
    const revoked: unknown[] = [];
    member.on('revoked', (event) => revoked.push(event));
    world.revoked.push(full.nodeId);
    await member.refreshRevocations();
    await new Promise((resolve) => setTimeout(resolve, 10));
    await expect(member.connect(full.nodeId)).rejects.toBeInstanceOf(
      PeerRevokedError
    );
    expect(revoked).toEqual([]);
    expect(member.isRevoked).toBe(false);
    await member.close();
  });

  it('fires when a full member refuses the hello as revoked', async () => {
    const { world, full, join } = setup();
    const member = await join();
    const revoked: unknown[] = [];
    member.on('revoked', (event) => revoked.push(event));
    world.revoked.push(member.nodeId);
    full.ops.set('network.hello', () => {
      throw new PeerRevokedError('certificate is revoked');
    });
    await expect(member.connect(full.nodeId)).rejects.toBeInstanceOf(
      PeerRevokedError
    );
    expect(revoked).toEqual([{ nodeId: full.nodeId }]);
    expect(member.isRevoked).toBe(true);
    await member.close();
  });

  it('fires when a full member closes the connection with 4001', async () => {
    const { full, join } = setup();
    const member = await join();
    const revoked: unknown[] = [];
    member.on('revoked', (event) => revoked.push(event));
    await member.connect(full.nodeId);
    await full.closeAll(4001, 'revoked');
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(revoked).toEqual([{ nodeId: full.nodeId }]);
    await expect(member.call(full.nodeId, 'echo')).resolves.toBeDefined();
    await member.close();
  });

  it('fires once when several full members say it', async () => {
    const { world, full, join } = setup();
    const other = world.addMember();
    const member = await join();
    const revoked: unknown[] = [];
    member.on('revoked', (event) => revoked.push(event));
    await member.connect(full.nodeId);
    await member.connect(other.nodeId);
    await full.closeAll(4001, 'revoked');
    await other.closeAll(4001, 'revoked');
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(revoked).toEqual([{ nodeId: full.nodeId }]);
    await member.close();
  });

  it('fires when the admin refuses the hello as revoked', async () => {
    const { world, join } = setup();
    const member = await join();
    const revoked: unknown[] = [];
    const stop = member.on('revoked', (event) => revoked.push(event));
    world.admin.ops.set('network.hello', () => {
      throw new PeerRevokedError('certificate is revoked');
    });
    await expect(member.connect(world.admin.nodeId)).rejects.toBeInstanceOf(
      PeerRevokedError
    );
    expect(revoked).toEqual([{ nodeId: world.admin.nodeId }]);
    stop();
    await expect(member.connect(world.admin.nodeId)).rejects.toBeInstanceOf(
      PeerCallError
    );
    expect(revoked).toHaveLength(1);
    await member.close();
  });

  it('shows a plain refusal as the error of the answer', async () => {
    const { full, join } = setup();
    full.ops.set('network.hello', () => {
      throw new PeerUnauthorizedError('no');
    });
    const member = await join();
    await expect(member.connect(full.nodeId)).rejects.toBeInstanceOf(
      PeerUnauthorizedError
    );
    await member.close();
  });
});

describe('forget', () => {
  it('clears the store', async () => {
    const { store, join } = setup();
    const member = await join();
    expect(await store.load()).not.toBeNull();
    await member.forget();
    expect(await store.load()).toBeNull();
  });
});
