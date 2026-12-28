import { afterAll, beforeAll, describe, expect, it } from 'vitest';

import { irohNodeTransport } from '../../src/peer-node.js';
import {
  PeerRevokedError,
  PeerStreamLimitError,
} from '../../src/peer/errors.js';
import { LightMember } from '../../src/peer/member.js';
import { RecoveringStream, withFullMember } from '../../src/peer/recovery.js';
import { MemoryMemberStore } from '../../src/peer/store.js';
import { PythonMember } from './python-member.js';

let python: PythonMember;
let routes: { call: string; bytes: string; hold: string; socket: string };
let admin: { nodeId: string };
let other: { nodeId: string };
const members: LightMember[] = [];

const transport = () => irohNodeTransport({ bindAddress: '127.0.0.1:0' });

/** The admin learns the address of member B from its own hello, a moment after the join. */
async function untilKnown(member: LightMember): Promise<void> {
  const wanted = (other.address.direct_addresses as string[])[0];
  const deadline = Date.now() + 30_000;
  for (;;) {
    const entry = (await member.refreshMembers()).find(
      (item) => item.nodeId === other.nodeId
    );
    if (entry?.address.directAddresses.includes(wanted)) return;
    if (Date.now() > deadline)
      throw new Error('member B did not reach the admin address book');
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

async function join(
  waitForB = true,
  labels: string[] = [],
  store = new MemoryMemberStore()
): Promise<LightMember> {
  const member = await LightMember.join(
    await python.invite(['device'], labels),
    {
      transport: transport(),
      store,
      application: 'peer-fixture',
      idleCheckMs: 0,
      helloTimeoutMs: 15_000,
      labels,
    }
  );
  members.push(member);
  if (waitForB) await untilKnown(member);
  return member;
}

beforeAll(async () => {
  python = await PythonMember.start();
  routes = await python.routes();
  admin = await python.address('admin');
  other = await python.address('b');
}, 240_000);

afterAll(async () => {
  for (const member of members) {
    await member.close().catch(() => undefined);
  }
  await python?.stop();
});

describe('Node.js light member against Python full members', () => {
  it('joins with a device invite and calls the admin and member B', async () => {
    const member = await join();
    const certificate = member.certificate;
    expect(certificate.permissions).toEqual(['peer.use']);
    expect(certificate.expiresAtMs - certificate.issuedAtMs).toBe(4000);
    expect(
      await member.call(admin.nodeId, routes.call, { value: 'one' })
    ).toEqual({ value: 'one' });
    expect(
      await member.call(other.nodeId, routes.call, { value: 'two' })
    ).toEqual({ value: 'two' });
  }, 60_000);

  it('reads a byte stream and a WebSocket route', async () => {
    const member = await join();
    const stream = await member.openStream(admin.nodeId, routes.bytes);
    const chunks: string[] = [];
    for await (const message of stream) {
      if (message.type === 'close') {
        expect(message.code).toBe(1000);
      } else {
        chunks.push(
          message.type === 'text'
            ? message.data
            : new TextDecoder().decode(message.data)
        );
      }
    }
    expect(chunks.join('')).toMatch(/"n": ?0[\s\S]*"n": ?1[\s\S]*"n": ?2/);

    const socket = await member.openStream(admin.nodeId, routes.socket);
    await socket.sendText('hello');
    expect(await socket.receive()).toEqual({
      type: 'text',
      data: 'echo:hello',
    });
    await socket.close(1000, 'done');
    expect(socket.closeCode).toBe(1000);
  }, 60_000);

  it('lists the full members and not the light member', async () => {
    const member = await join();
    const list = await member.refreshMembers();
    const ids = list.map((entry) => entry.nodeId).sort();
    expect(ids).toEqual([admin.nodeId, other.nodeId].sort());
    expect(ids).not.toContain(member.nodeId);
  }, 60_000);

  it('renews the certificate before it expires', async () => {
    const member = await join();
    const first = member.certificate;
    await member.connect(admin.nodeId);
    let renewed = null;
    while (renewed === null) {
      renewed = await member.renewIfDue();
      if (renewed === null)
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    expect(renewed).not.toBeNull();
    expect((renewed?.expiresAtMs ?? 0) > first.expiresAtMs).toBe(true);
  }, 60_000);

  it('keeps working on the admin and on member B after a role change', async () => {
    const member = await join();
    await member.call(admin.nodeId, routes.call, { value: 'x' });
    await member.call(other.nodeId, routes.call, { value: 'x' });
    const { serial } = member.certificate;
    const closed = new Promise((done) =>
      member.on('closed', (event) => {
        if (event.nodeId === other.nodeId) done(event.code);
      })
    );
    await python.grant(member.nodeId, ['phone']);
    expect(
      await member.call(admin.nodeId, routes.call, { value: 'admin' })
    ).toEqual({ value: 'admin' });
    expect(member.certificate.serial).not.toBe(serial);
    expect(await closed).toBe(4002);
    expect(
      await member.call(other.nodeId, routes.call, { value: 'b' })
    ).toEqual({ value: 'b' });
  }, 60_000);

  it('opens from the store after a role change while it was closed', async () => {
    const store = new MemoryMemberStore();
    const member = await join(false, [], store);
    await member.close();
    await python.grant(member.nodeId, ['phone']);
    const again = await LightMember.open({
      transport: transport(),
      store,
      idleCheckMs: 0,
      helloTimeoutMs: 15_000,
    });
    members.push(again);
    expect(
      await again.call(admin.nodeId, routes.call, { value: 'again' })
    ).toEqual({ value: 'again' });
  }, 60_000);

  it('lists the light session on the full member and clears it after close', async () => {
    const member = await join(false, ['name.node']);
    await member.call(admin.nodeId, routes.call, { value: 'x' });
    const listed = (await python.lightSessions('admin')).find(
      (item) => item.nodeId === member.nodeId
    );
    expect(listed?.labels).toEqual(['name.node']);
    await member.close();
    const deadline = Date.now() + 30_000;
    for (;;) {
      const sessions = await python.lightSessions('admin');
      if (!sessions.some((item) => item.nodeId === member.nodeId)) break;
      if (Date.now() > deadline)
        throw new Error('the light session stayed listed');
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
  }, 90_000);

  it('shows the labels of the invite in the light session', async () => {
    const member = await LightMember.join(
      await python.invite(['device'], ['name.phone']),
      {
        transport: transport(),
        store: new MemoryMemberStore(),
        application: 'peer-fixture',
        idleCheckMs: 0,
        helloTimeoutMs: 15_000,
      }
    );
    members.push(member);
    await member.call(admin.nodeId, routes.call, { value: 'x' });
    const listed = (await python.lightSessions('admin')).find(
      (item) => item.nodeId === member.nodeId
    );
    expect(listed?.labels).toEqual(['name.phone']);
  }, 90_000);

  it('the admin lists an offline and a revoked light member', async () => {
    const member = await join(false, ['name.tablet']);
    await member.close();
    const find = async () =>
      (await python.lightMembers()).find((item) => item.nodeId === member.nodeId);
    expect(await find()).toEqual({
      nodeId: member.nodeId,
      labels: ['name.tablet'],
      revoked: false,
    });
    await python.revoke(member.nodeId);
    expect((await find())?.revoked).toBe(true);
  }, 60_000);

  it('closes the light sessions on the admin and on member B with 4001 and measures the delays', async () => {
    const member = await join();
    const onAdmin = await member.openStream(admin.nodeId, routes.hold);
    const onB = await member.openStream(other.nodeId, routes.hold);
    const started = Date.now();
    await python.revoke(member.nodeId);
    const closeOf = async (stream: typeof onAdmin) => {
      for (;;) {
        const message = await stream.receive();
        if (message.type === 'close')
          return { code: message.code, at: Date.now() - started };
      }
    };
    const [first, second] = await Promise.all([closeOf(onAdmin), closeOf(onB)]);
    console.log(
      'revocation close latency (ms):',
      JSON.stringify({ admin: first.at, b: second.at })
    );
    expect([first.code, second.code]).toEqual([4001, 4001]);
    expect(first.at).toBeLessThan(10_000);
    expect(second.at).toBeLessThan(10_000);
  }, 90_000);

  it('refuses the fifth stream with PeerStreamLimitError and accepts it after one closes', async () => {
    const member = await join(false);
    const open = () => member.openStream(admin.nodeId, routes.hold);
    const streams = [await open(), await open(), await open(), await open()];
    await expect(open()).rejects.toBeInstanceOf(PeerStreamLimitError);
    await streams[0].close(1000, 'done');
    const deadline = Date.now() + 15_000;
    for (;;) {
      try {
        streams.push(await open());
        break;
      } catch (error) {
        if (!(error instanceof PeerStreamLimitError) || Date.now() > deadline)
          throw error;
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
    }
  }, 60_000);

  it('reopens from the store after the transport closes', async () => {
    const store = new MemoryMemberStore();
    const member = await join(false, [], store);
    const certificate = member.certificate;
    const stream = await member.openStream(admin.nodeId, routes.hold);
    await member.close();
    for (;;) {
      const message = await stream.receive();
      if (message.type === 'close') break;
    }
    const again = await LightMember.open({
      transport: transport(),
      store,
      idleCheckMs: 0,
      helloTimeoutMs: 15_000,
    });
    members.push(again);
    expect(again.nodeId).toBe(member.nodeId);
    expect(again.certificate.issuedAtMs).toBe(certificate.issuedAtMs);
    const second = await again.openStream(admin.nodeId, routes.hold);
    expect(await second.receive()).toMatchObject({ type: 'text' });
    expect(
      await again.call(admin.nodeId, routes.call, { value: 'again' })
    ).toEqual({ value: 'again' });
  }, 60_000);

  it('opens a recovering stream again after a role change', async () => {
    const member = await join();
    const first = member.certificate;
    const opened: string[] = [];
    const stream = new RecoveringStream({
      minDelayMs: 50,
      open: () => member.openStream(other.nodeId, routes.hold),
      message: (message) => void opened.push(message.type),
    });
    const until = async (check: () => boolean) => {
      const deadline = Date.now() + 30_000;
      while (!check()) {
        if (Date.now() > deadline)
          throw new Error('the condition did not hold');
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
    };
    await until(() => opened.length === 1);
    await python.grant(member.nodeId, ['phone']);
    await until(() => opened.length === 2);
    expect(member.certificate.issuedAtMs).toBeGreaterThan(first.issuedAtMs);
    expect(member.isRevoked).toBe(false);
    for (const nodeId of [admin.nodeId, other.nodeId]) {
      expect(await member.call(nodeId, routes.call, { value: 'new' })).toEqual({
        value: 'new',
      });
    }
    expect(
      await withFullMember(member, (nodeId) =>
        member.call(nodeId, routes.call, { value: 'any' })
      )
    ).toEqual({ value: 'any' });
    await stream.close();
  }, 90_000);

  it('refuses a revoked full member before any hello', async () => {
    const member = await join();
    await member.refreshMembers();
    const revokedId = await python.revokeB();
    expect(revokedId).toBe(other.nodeId);
    await member.refreshRevocations();
    const before = member.openSessions;
    await expect(member.connect(other.nodeId)).rejects.toBeInstanceOf(
      PeerRevokedError
    );
    expect(member.openSessions).toEqual(before);
  }, 60_000);

  it('ends open streams with 4001 when the admin revokes the light member', async () => {
    const member = await join(false);
    const stream = await member.openStream(admin.nodeId, routes.hold);
    const socket = await member.openStream(admin.nodeId, routes.socket);
    await socket.sendText('ping');
    expect(await socket.receive()).toEqual({ type: 'text', data: 'echo:ping' });
    const revoked: unknown[] = [];
    member.on('revoked', (event) => revoked.push(event));
    const closes: unknown[] = [];
    member.on('closed', (event) => closes.push(event));

    const started = Date.now();
    await python.revoke(member.nodeId);
    const ended = await Promise.all([
      (async () => {
        for (;;) {
          const message = await stream.receive();
          if (message.type === 'close')
            return { code: message.code, at: Date.now() - started };
        }
      })(),
      (async () => {
        for (;;) {
          const message = await socket.receive();
          if (message.type === 'close')
            return { code: message.code, at: Date.now() - started };
        }
      })(),
    ]);
    console.log('revocation close latency (ms):', JSON.stringify(ended));
    expect(ended.map((item) => item.code)).toEqual([4001, 4001]);
    await new Promise((resolve) => setTimeout(resolve, 200));
    expect(closes).toContainEqual({
      nodeId: admin.nodeId,
      code: 4001,
      reason: 'revoked',
    });
    expect(revoked).toEqual([{ nodeId: admin.nodeId }]);
    await expect(member.connect(admin.nodeId)).rejects.toBeInstanceOf(
      PeerRevokedError
    );
  }, 90_000);
});
