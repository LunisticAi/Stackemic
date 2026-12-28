import { describe, expect, it } from 'vitest';

import { irohNodeTransport } from '../../src/peer-node.js';
import { PeerStreamClosedError, ProtocolError } from '../../src/peer/errors.js';
import { newSecretKey, nodeIdOf } from '../../src/peer/identity.js';
import type { PeerConnection, PeerStream } from '../../src/peer/transport.js';

const ALPN = new TextEncoder().encode('stackemic/test/1');

// Server side: the test uses a second endpoint that accepts, through the binding directly.
async function server() {
  const iroh = await import('@number0/iroh');
  const secret = newSecretKey();
  const builder = iroh.Endpoint.builder();
  builder.applyMinimal();
  builder.secretKey(Array.from(secret));
  builder.relayMode(iroh.RelayMode.disabled());
  builder.alpns([Array.from(ALPN)]);
  builder.bindAddr('127.0.0.1:0');
  const endpoint = await builder.bind();
  const addr = endpoint.addr();
  return {
    iroh,
    endpoint,
    address: {
      nodeId: nodeIdOf(secret),
      relayUrl: null,
      directAddresses: endpoint.boundSockets(),
    },
    addr,
  };
}

async function client() {
  const secretKey = newSecretKey();
  const endpoint = await irohNodeTransport({ bindAddress: '127.0.0.1:0' }).bind(
    {
      secretKey,
      alpns: [],
    }
  );
  return { endpoint, secretKey };
}

describe('irohNodeTransport', () => {
  it('refuses a transport without a relay or a bind address, and an http relay', () => {
    expect(() => irohNodeTransport()).toThrow(ProtocolError);
    expect(() =>
      irohNodeTransport({ relays: ['http://relay.example'] })
    ).toThrow(/https/);
    expect(() =>
      irohNodeTransport({
        relays: ['http://relay.example'],
        allowInsecureRelays: true,
      })
    ).not.toThrow();
  });

  it('dials by direct address, echoes bytes, and reads the close text', async () => {
    const remote = await server();
    const accepted = (async () => {
      const incoming = await remote.endpoint.acceptNext();
      const connection = await (await incoming!.accept()).connect();
      const pair = await connection.acceptBi();
      const data = await pair.recv.read(1024);
      await pair.send.writeAll(data);
      await pair.send.finish();
      return connection;
    })();
    const { endpoint, secretKey } = await client();
    expect(endpoint.nodeId).toBe(nodeIdOf(secretKey));
    const connection: PeerConnection = await endpoint.connect(
      remote.address,
      ALPN
    );
    expect(connection.remoteNodeId).toBe(remote.address.nodeId);
    const stream: PeerStream = await connection.openStream();
    await stream.send(new Uint8Array([1, 2, 3]));
    await stream.finish();
    expect(await stream.readExact(3)).toEqual(new Uint8Array([1, 2, 3]));
    expect(await stream.read(10)).toBeNull();
    const serverSide = await accepted;
    const closing = connection.closed();
    serverSide.close(
      4001n,
      Array.from(new TextEncoder().encode('4001 revoked'))
    );
    expect(await closing).toEqual({ code: 4001, reason: 'revoked' });
    await endpoint.close();
    await remote.endpoint.close();
  });

  it('sends the close text of a local close', async () => {
    const remote = await server();
    const accepted = (async () => {
      const incoming = await remote.endpoint.acceptNext();
      return await (await incoming!.accept()).connect();
    })();
    const { endpoint } = await client();
    const connection = await endpoint.connect(remote.address, ALPN);
    const serverSide = await accepted;
    const seen = serverSide.closed().then(() => serverSide.closeReason());
    await connection.close(1000, 'bye');
    expect(await seen).toContain('1000 bye');
    expect(await connection.closed()).toEqual({ code: 1000, reason: 'bye' });
    await endpoint.close();
    await remote.endpoint.close();
  });

  it('maps a reset stream to the reset code', async () => {
    const remote = await server();
    const accepted = (async () => {
      const incoming = await remote.endpoint.acceptNext();
      const connection = await (await incoming!.accept()).connect();
      const pair = await connection.acceptBi();
      await pair.recv.read(16);
      await pair.send.reset(4004n);
      return connection;
    })();
    const { endpoint } = await client();
    const connection = await endpoint.connect(remote.address, ALPN);
    const stream = await connection.openStream();
    await stream.send(new Uint8Array([1]));
    const failure = await stream.read(10).catch((error) => error);
    expect(failure).toBeInstanceOf(PeerStreamClosedError);
    expect(failure.closeCode).toBe(4004);
    await accepted;
    await endpoint.close();
    await remote.endpoint.close();
  });

  it('refuses an incoming connection', async () => {
    const { endpoint } = await client();
    const remote = await server();
    const iroh = remote.iroh;
    const target = new iroh.EndpointAddr(
      iroh.EndpointId.fromString(endpoint.nodeId),
      null,
      endpoint.address().directAddresses
    );
    await expect(
      remote.endpoint.connect(target, Array.from(ALPN))
    ).rejects.toThrow();
    await endpoint.close();
    await remote.endpoint.close();
  });
});
