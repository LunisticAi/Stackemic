import { describe, expect, it } from 'vitest';

import { toBase64 } from '../../src/peer/bytes.js';
import { PeerChannel } from '../../src/peer/channel.js';
import {
  CertificateExpiredError,
  CertificateSupersededError,
  MembershipError,
  PeerCallError,
  PeerRevokedError,
  PeerStreamLimitError,
  PeerUnauthorizedError,
  PeerUnavailableError,
  ProtocolError,
} from '../../src/peer/errors.js';
import {
  decodeCloseFrame,
  FRAME_CLOSE,
  FrameReader,
  encodeCloseFrame,
  encodeFrame,
  FRAME_BYTES,
  FRAME_TEXT,
} from '../../src/peer/framing.js';
import { newSecretKey, nodeIdOf } from '../../src/peer/identity.js';
import { openSession } from '../../src/peer/session.js';
import type { MemberState } from '../../src/peer/store.js';
import {
  issueCertificate,
  ScriptedWorld,
  type ScriptedMember,
} from './scripted.js';

async function setup(world = new ScriptedWorld()) {
  const secretKey = newSecretKey();
  const nodeId = nodeIdOf(secretKey);
  const state: MemberState = {
    secretKey,
    nodeId,
    networkId: world.networkId,
    adminId: world.admin.nodeId,
    adminAddress: world.admin.address,
    application: world.application,
    certificate: issueCertificate({
      networkSecret: world.networkSecret,
      node: nodeId,
      application: world.application,
      permissions: ['peer.use'],
      nowMs: world.now(),
      ttlMs: 60_000,
    }),
    members: [],
    revoked: [],
    labels: [],
  };
  const endpoint = await world.net.transport().bind({ secretKey, alpns: [] });
  const member = world.members[0];
  return { world, state, endpoint, member };
}

const lightHello = (member: ScriptedMember) => member.hellos[0];

describe('openSession', () => {
  it('sends the light hello and accepts a valid full member', async () => {
    const { state, endpoint, member } = await setup();
    member.calls.set('echo', (payload) => payload);
    const session = await openSession(endpoint, member.address, state);
    const hello = lightHello(member);
    expect(hello).toMatchObject({
      purpose: 'call',
      member: 'light',
      application: state.application,
      labels: [],
      protocols: [10],
      stackemic_version: null,
      application_version: null,
      replication_digest: null,
      certificate: state.certificate,
    });
    expect((hello.address as { node_id: string }).node_id).toBe(state.nodeId);
    expect(
      await session.request('network.call', {
        route: 'echo',
        payload: { a: 1 },
      })
    ).toEqual({
      data: { a: 1 },
    });
    expect(session.nodeId).toBe(member.nodeId);
    expect(session.certificateExpiresAtMs).toBeGreaterThan(Date.now());
  });

  it('throws the error class of a refused hello and closes with 1002', async () => {
    const cases: [PeerCallError, new (...args: never[]) => PeerCallError][] = [
      [new PeerRevokedError('revoked'), PeerRevokedError],
      [new CertificateSupersededError('old'), CertificateSupersededError],
      [new PeerUnauthorizedError('no'), PeerUnauthorizedError],
      [new MembershipError('bad'), MembershipError],
      [new ProtocolError('odd'), ProtocolError],
    ];
    for (const [failure, kind] of cases) {
      const { state, endpoint, member } = await setup();
      member.ops.set('network.hello', () => {
        throw failure;
      });
      await expect(
        openSession(endpoint, member.address, state)
      ).rejects.toBeInstanceOf(kind);
      const server = member.sessions[0].connection;
      expect(await server.closed()).toEqual({
        code: 1002,
        reason: 'hello failed',
      });
    }
  });

  async function refused(
    change: (
      member: ScriptedMember,
      state: MemberState,
      world: ScriptedWorld
    ) => void,
    pattern: RegExp | typeof PeerCallError
  ) {
    const { world, state, endpoint, member } = await setup();
    change(member, state, world);
    const failure = openSession(endpoint, member.address, state);
    if (typeof pattern === 'function') {
      await expect(failure).rejects.toBeInstanceOf(pattern);
    } else {
      await expect(failure).rejects.toThrow(pattern);
    }
    expect((await member.sessions[0].connection.closed()).code).toBe(1002);
  }

  it('refuses a certificate of another network', async () => {
    await refused((member, state, world) => {
      member.helloAnswer = (body) => ({
        ...body,
        certificate: issueCertificate({
          networkSecret: newSecretKey(),
          node: member.nodeId,
          application: world.application,
          permissions: ['peer.use'],
          nowMs: world.now(),
          ttlMs: 60_000,
        }),
      });
    }, /another network/);
  });

  it('refuses an expired certificate', async () => {
    await refused((member, _state, world) => {
      member.helloAnswer = (body) => ({
        ...body,
        certificate: issueCertificate({
          networkSecret: world.networkSecret,
          node: member.nodeId,
          application: world.application,
          permissions: ['peer.use'],
          nowMs: world.now() - 120_000,
          ttlMs: 60_000,
        }),
      });
    }, CertificateExpiredError);
  });

  it('refuses a revoked full member', async () => {
    await refused((member, state) => {
      state.revoked = [member.nodeId];
    }, PeerRevokedError);
  });

  it('refuses a certificate of another node', async () => {
    await refused((member, _state, world) => {
      member.helloAnswer = (body) => ({
        ...body,
        certificate: issueCertificate({
          networkSecret: world.networkSecret,
          node:
            world.admin.nodeId === member.nodeId
              ? 'f'.repeat(64)
              : world.admin.nodeId,
          application: world.application,
          permissions: ['peer.use'],
          nowMs: world.now(),
          ttlMs: 60_000,
        }),
      });
    }, /connected node/);
  });

  it('refuses another protocol, another application, and a light answer', async () => {
    await refused((member) => {
      member.helloAnswer = (body) => ({ ...body, protocols: [9] });
    }, /protocol incompatible/);
    await refused((member) => {
      member.helloAnswer = (body) => ({ ...body, application: 'other' });
    }, /application/);
    await refused((member) => {
      member.helloAnswer = (body) => ({ ...body, member: 'light' });
    }, /not a full member/);
  });

  it('times out when the hello is not answered', async () => {
    const { state, endpoint, member } = await setup();
    member.ops.set('network.hello', () => new Promise<never>(() => undefined));
    await expect(
      openSession(endpoint, member.address, state, { timeoutMs: 50 })
    ).rejects.toBeInstanceOf(PeerUnavailableError);
  });
});

describe('connection close', () => {
  it('maps the close code to the error class', async () => {
    const cases: [number, string, new (...args: never[]) => PeerCallError][] = [
      [4001, 'revoked', PeerRevokedError],
      [4002, 'superseded', CertificateSupersededError],
      [4003, 'expired', CertificateExpiredError],
      [1000, 'ended', PeerUnavailableError],
      [4000, 'idle', PeerUnavailableError],
    ];
    for (const [code, reason, kind] of cases) {
      const { state, endpoint, member } = await setup();
      const session = await openSession(endpoint, member.address, state);
      await member.sessions[0].connection.close(code, reason);
      expect(await session.closed).toBeInstanceOf(kind);
      expect(session.isClosed).toBe(true);
      await expect(
        session.request('network.call', { route: 'x' })
      ).rejects.toBeInstanceOf(kind);
    }
  });

  it('maps a close that arrives while a request waits', async () => {
    const { state, endpoint, member } = await setup();
    member.ops.set('network.slow', () => new Promise<never>(() => undefined));
    const session = await openSession(endpoint, member.address, state);
    const pending = session.request('network.slow');
    await new Promise((resolve) => setTimeout(resolve, 10));
    await member.sessions[0].connection.close(4001, 'revoked');
    await expect(pending).rejects.toBeInstanceOf(PeerRevokedError);
  });
});

describe('route streams', () => {
  it('carries text, bytes and a close', async () => {
    const { state, endpoint, member } = await setup();
    member.routes.set('echo', async (stream) => {
      const reader = new FrameReader(stream);
      await stream.send(
        encodeFrame(FRAME_TEXT, new TextEncoder().encode('hello'))
      );
      await stream.send(encodeFrame(FRAME_BYTES, new Uint8Array([1, 2, 3])));
      for (;;) {
        const frame = await reader.next(1 << 20);
        if (frame === null) {
          return;
        }
        if (frame.kind === FRAME_CLOSE) {
          const { code, reason } = decodeCloseFrame(frame.payload);
          await stream.send(encodeCloseFrame(code, reason));
          await stream.finish();
          return;
        }
        await stream.send(encodeFrame(frame.kind, frame.payload));
      }
    });
    const session = await openSession(endpoint, member.address, state);
    const channel = await session.openRouteStream('echo', { n: 1 });
    expect(session.holds).toBe(1);
    expect(await channel.receive()).toEqual({ type: 'text', data: 'hello' });
    expect(await channel.receive()).toEqual({
      type: 'bytes',
      data: new Uint8Array([1, 2, 3]),
    });
    await channel.sendText('again');
    expect(await channel.receive()).toEqual({ type: 'text', data: 'again' });
    await channel.sendBytes(new Uint8Array([9]));
    expect(await channel.receive()).toEqual({
      type: 'bytes',
      data: new Uint8Array([9]),
    });
    await channel.close(1000, 'bye');
    expect(channel.closed).toBe(true);
    expect(channel.closeCode).toBe(1000);
    expect(session.holds).toBe(0);
    await expect(channel.sendText('late')).rejects.toThrow(/closed/);
    expect(await channel.receive()).toEqual({
      type: 'close',
      code: 1000,
      reason: 'bye',
    });
  });

  it('iterates the messages and ends with the close of the peer', async () => {
    const { state, endpoint, member } = await setup();
    member.routes.set('events', async (stream) => {
      await stream.send(
        encodeFrame(FRAME_TEXT, new TextEncoder().encode('one'))
      );
      await stream.send(encodeFrame(FRAME_BYTES, new Uint8Array([7])));
      await stream.send(encodeCloseFrame(1000, 'done'));
      await stream.finish();
    });
    const session = await openSession(endpoint, member.address, state);
    const channel = await session.openRouteStream('events');
    const seen = [];
    for await (const message of channel) {
      seen.push(message);
    }
    expect(seen).toEqual([
      { type: 'text', data: 'one' },
      { type: 'bytes', data: new Uint8Array([7]) },
      { type: 'close', code: 1000, reason: 'done' },
    ]);
    expect(channel.closeReason).toBe('done');
  });

  it('ends with 1006 when the stream ends without a close frame, and with the reset code', async () => {
    const { state, endpoint, member } = await setup();
    member.routes.set('cut', async (stream) => {
      await stream.finish();
    });
    member.routes.set('reset', async (stream) => {
      await stream.reset(4004);
    });
    const session = await openSession(endpoint, member.address, state);
    expect(
      await (await session.openRouteStream('cut')).receive()
    ).toMatchObject({
      type: 'close',
      code: 1006,
    });
    expect(
      await (await session.openRouteStream('reset')).receive()
    ).toMatchObject({
      type: 'close',
      code: 4004,
    });
  });

  it('answers a WebSocket refusal with a close code', async () => {
    const { state, endpoint, member } = await setup();
    member.refuseRoutes.set('r403', 403);
    member.refuseRoutes.set('r404', 404);
    member.refuseRoutes.set('r503', 503);
    member.refuseRoutes.set('r500', 500);
    const session = await openSession(endpoint, member.address, state);
    const codes: Record<string, number> = {
      r403: 1008,
      r404: 4004,
      r503: 1013,
      r500: 1011,
    };
    for (const [route, code] of Object.entries(codes)) {
      const channel = await session.openRouteStream(route);
      expect(channel).toBeInstanceOf(PeerChannel);
      expect(await channel.receive()).toEqual({
        type: 'close',
        code,
        reason: 'refused',
      });
      expect(session.holds).toBe(0);
    }
  });

  it('maps a stream_limit refusal to a retryable PeerStreamLimitError', async () => {
    const { state, endpoint, member } = await setup();
    member.refuseRoutes.set('busy', 429);
    member.refuseCodes.set('busy', 'stream_limit');
    const session = await openSession(endpoint, member.address, state);
    const failure = await session.openRouteStream('busy').catch((e) => e);
    expect(failure).toBeInstanceOf(PeerStreamLimitError);
    expect(failure).toMatchObject({
      code: 'stream_limit',
      status: 429,
      retryable: true,
    });
  });

  it('refuses an unknown route with the error class of the answer', async () => {
    const { state, endpoint, member } = await setup();
    const session = await openSession(endpoint, member.address, state);
    await expect(session.openRouteStream('missing')).rejects.toBeInstanceOf(
      PeerUnauthorizedError
    );
  });

  it('refuses a message that is larger than the limit', async () => {
    const { state, endpoint, member } = await setup();
    member.routes.set('quiet', async () => undefined);
    const session = await openSession(endpoint, member.address, state, {
      maxBytes: 4000,
    });
    const channel = await session.openRouteStream('quiet');
    await expect(channel.sendText('x'.repeat(5000))).rejects.toThrow(
      RangeError
    );
    expect(toBase64(new Uint8Array([1]))).toBe('AQ==');
  });
});
