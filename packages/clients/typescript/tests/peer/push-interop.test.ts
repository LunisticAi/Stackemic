import { afterAll, beforeAll, describe, expect, it } from 'vitest';

import { irohNodeTransport } from '../../src/peer-node.js';
import { LightMember } from '../../src/peer/member.js';
import { MemoryMemberStore } from '../../src/peer/store.js';
import { generatePushKeys } from '../../src/push.js';
import { PythonMember } from './python-member.js';

let python: PythonMember;
let routes: { push_register: string | null };
let admin: { nodeId: string };
const members: LightMember[] = [];

/** Poll `check` until it answers true; the registration reaches member B through replication. */
async function until(check: () => Promise<boolean>, what: string) {
  const deadline = Date.now() + 30_000;
  while (!(await check())) {
    if (Date.now() > deadline) throw new Error(`timed out: ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

async function registered(): Promise<LightMember> {
  // The "browser" role keeps the default certificate lifetime, so the registration stays eligible.
  const member = await LightMember.join(await python.invite(['browser']), {
    transport: irohNodeTransport({ bindAddress: '127.0.0.1:0' }),
    store: new MemoryMemberStore(),
    application: 'peer-fixture',
    idleCheckMs: 0,
    helloTimeoutMs: 15_000,
  });
  members.push(member);
  const keys = await generatePushKeys();
  await member.call(admin.nodeId, routes.push_register as string, {
    platform: 'apns',
    endpoint: 'token-1',
    p256dh: keys.p256dh,
    auth: keys.auth,
    label: 'phone',
  });
  return member;
}

beforeAll(async () => {
  python = await PythonMember.start({ push: true });
  routes = await python.routes();
  admin = await python.address('admin');
}, 240_000);

afterAll(async () => {
  for (const member of members) await member.close().catch(() => undefined);
  await python?.stop();
});

describe('push through a protocol 9 light session', () => {
  it('registers through the admin and receives one delivery sent by member B', async () => {
    const member = await registered();
    await until(
      () => python.pushRegistration('b', member.nodeId),
      'registration on member B'
    );
    const receipt = await python.pushSend('b', [member.nodeId]);
    expect(receipt.enqueued).toEqual([member.nodeId]);
    await until(
      async () => (await python.pushRequests()) === 1,
      'one relay request'
    );
    await new Promise((resolve) => setTimeout(resolve, 500));
    expect(await python.pushRequests()).toBe(1);
  }, 120_000);

  it('a revoke deletes the registration and stops delivery', async () => {
    const member = await registered();
    await until(
      () => python.pushRegistration('b', member.nodeId),
      'registration on member B'
    );
    const before = await python.pushRequests();
    await python.revoke(member.nodeId);
    await until(
      () => python.isRevoked('b', member.nodeId),
      'revocation on member B'
    );
    // A send finds the revoked certificate, skips the target and deletes the registration.
    const receipt = await python.pushSend('b', [member.nodeId]);
    expect(receipt.enqueued).toEqual([]);
    expect(['not_eligible', 'not_registered']).toContain(
      receipt.skipped[0].reason
    );
    await until(
      async () => !(await python.pushRegistration('b', member.nodeId)),
      'registration removed on member B'
    );
    await new Promise((resolve) => setTimeout(resolve, 500));
    expect(await python.pushRequests()).toBe(before);
  }, 120_000);
});
