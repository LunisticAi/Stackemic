import { describe, expect, it } from 'vitest';

import { bridgeTransport } from '../../src/peer/bridge.js';
import { PeerStreamClosedError, ProtocolError } from '../../src/peer/errors.js';
import { newSecretKey, nodeIdOf } from '../../src/peer/identity.js';
import { nodeBridge } from './node-bridge.js';

const ALPN = new TextEncoder().encode('stackemic/test/1');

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
  return {
    iroh,
    endpoint,
    address: {
      nodeId: nodeIdOf(secret),
      relayUrl: null,
      directAddresses: endpoint.boundSockets(),
    },
  };
}

async function accept(remote: Awaited<ReturnType<typeof server>>) {
  const incoming = await remote.endpoint.acceptNext();
  return await (await incoming!.accept()).connect();
}

async function client() {
  const secretKey = newSecretKey();
  const endpoint = await bridgeTransport(nodeBridge()).bind({
    secretKey,
    alpns: [],
  });
  return { endpoint, secretKey };
}

describe('bridgeTransport over the Node fake', () => {
  it('binds, dials, echoes bytes and reads the close text', async () => {
    const remote = await server();
    const accepted = (async () => {
      const connection = await accept(remote);
      const pair = await connection.acceptBi();
      const data = await pair.recv.read(1024);
      await pair.send.writeAll(data);
      await pair.send.finish();
      return connection;
    })();
    const { endpoint, secretKey } = await client();
    expect(endpoint.nodeId).toBe(nodeIdOf(secretKey));
    expect(endpoint.address().nodeId).toBe(endpoint.nodeId);
    const connection = await endpoint.connect(remote.address, ALPN);
    expect(connection.remoteNodeId).toBe(remote.address.nodeId);
    const stream = await connection.openStream();
    await stream.send(new Uint8Array([1, 2, 3]));
    await stream.finish();
    expect(await stream.readExact(3)).toEqual(new Uint8Array([1, 2, 3]));
    expect(await stream.read(10)).toBeNull();
    await expect(stream.readExact(1)).rejects.toBeInstanceOf(ProtocolError);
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
    const accepted = accept(remote);
    const { endpoint } = await client();
    const connection = await endpoint.connect(remote.address, ALPN);
    const serverSide = await accepted;
    const seen = serverSide.closed().then(() => serverSide.closeReason());
    await connection.close(4002, 'superseded');
    expect(await seen).toContain('4002 superseded');
    expect(await connection.closed()).toEqual({
      code: 4002,
      reason: 'superseded',
    });
    await endpoint.close();
    await remote.endpoint.close();
  });

  it('maps a reset stream to the reset code', async () => {
    const remote = await server();
    const accepted = (async () => {
      const connection = await accept(remote);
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

  it('fails on an unknown stream ID', async () => {
    const bridge = nodeBridge();
    await bridge.bind({ secretKey: newSecretKey(), alpns: [], relays: [] });
    await expect(bridge.read('stream-99', 1)).rejects.toThrow(/unknown stream/);
    await expect(bridge.openStream('connection-99')).rejects.toThrow(
      /unknown connection/
    );
    await bridge.closeEndpoint();
  });

  it('fails a send and gives no data after the local side reset and stopped the stream', async () => {
    const remote = await server();
    const accepted = (async () => {
      const connection = await accept(remote);
      await connection.acceptBi();
      return connection;
    })();
    const { endpoint } = await client();
    const connection = await endpoint.connect(remote.address, ALPN);
    const stream = await connection.openStream();
    await stream.send(new Uint8Array([1]));
    await accepted;
    await stream.reset(7);
    await stream.stop(7);
    await expect(stream.send(new Uint8Array([2]))).rejects.toBeInstanceOf(
      Error
    );
    expect(await stream.read(1).catch(() => null)).toBeNull();
    await endpoint.close();
    await remote.endpoint.close();
  });

  it('refuses an incoming connection', async () => {
    const { endpoint } = await client();
    const remote = await server();
    const target = new remote.iroh.EndpointAddr(
      remote.iroh.EndpointId.fromString(endpoint.nodeId),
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
