import { afterAll, describe, expect, it } from 'vitest';

import { LightMember } from '../../src/peer/member.js';
import { MemoryMemberStore } from '../../src/peer/store.js';
import { irohNodeTransport } from '../../src/peer-node.js';
import { PythonMember } from './python-member.js';

let member: PythonMember | undefined;

afterAll(async () => {
  await member?.stop();
});

describe('Python full member fixture', () => {
  it('starts with the push application and names its register route', async () => {
    member = await PythonMember.start({ push: true });
    const routes = await member.routes();
    expect(typeof routes.push_register).toBe('string');
    expect(await member.pushRequests()).toBe(0);
    await member.stop();
    member = undefined;
  }, 240_000);

  it('pumps the bytes that a phone member asks for', async () => {
    member = await PythonMember.start();
    const routes = await member.routes();
    const admin = await member.address('admin');
    const light = await LightMember.join(
      await member.invite(['phone'], [], 120),
      {
        transport: irohNodeTransport({ bindAddress: '127.0.0.1:0' }),
        store: new MemoryMemberStore(),
        application: 'peer-fixture',
        idleCheckMs: 0,
        helloTimeoutMs: 15_000,
      }
    );
    try {
      const socket = await light.openStream(admin.nodeId, routes.pump);
      await socket.sendText(JSON.stringify({ bytes: 200_000 }));
      let received = 0;
      let code = null;
      for await (const message of socket) {
        if (message.type === 'close') code = message.code;
        else received += message.data.length;
      }
      expect([received, code]).toEqual([200_000, 1000]);
    } finally {
      await light.close();
      await member.stop();
      member = undefined;
    }
  }, 240_000);

  it('starts, answers invite and address, and stops', async () => {
    member = await PythonMember.start();
    const ticket = await member.invite(['device']);
    expect(ticket.startsWith('stkn1.')).toBe(true);
    const admin = await member.address('admin');
    const b = await member.address('b');
    expect(admin.nodeId).toMatch(/^[0-9a-f]{64}$/);
    expect(b.nodeId).toMatch(/^[0-9a-f]{64}$/);
    expect(admin.nodeId).not.toBe(b.nodeId);
    expect(admin.address.node_id).toBe(admin.nodeId);
    await member.stop();
    member = undefined;
  }, 240_000);
});
