import {
  PeerStreamClosedError,
  PeerUnavailableError,
  ProtocolError,
} from '../../src/peer/errors.js';
import { nodeIdOf } from '../../src/peer/identity.js';
import type {
  PeerAddress,
  PeerConnection,
  PeerEndpoint,
  PeerStream,
  PeerTransport,
} from '../../src/peer/transport.js';

/** One direction of a stream: bytes that the writer sends and the reader takes. */
class Pipe {
  private chunks: Uint8Array[] = [];
  private waiters: (() => void)[] = [];
  private ended = false;
  failure: Error | null = null;

  push(data: Uint8Array): void {
    this.chunks.push(data.slice());
    this.wake();
  }

  end(): void {
    this.ended = true;
    this.wake();
  }

  fail(error: Error): void {
    this.failure ??= error;
    this.wake();
  }

  private wake(): void {
    for (const waiter of this.waiters.splice(0)) {
      waiter();
    }
  }

  async take(limit: number): Promise<Uint8Array | null> {
    for (;;) {
      if (this.chunks.length > 0) {
        const chunk = this.chunks[0];
        if (chunk.length <= limit) {
          this.chunks.shift();
          return chunk;
        }
        this.chunks[0] = chunk.subarray(limit);
        return chunk.subarray(0, limit);
      }
      if (this.failure !== null) {
        throw this.failure;
      }
      if (this.ended) {
        return null;
      }
      await new Promise<void>((resolve) => this.waiters.push(resolve));
    }
  }
}

class MemoryStream implements PeerStream {
  stoppedWith: number | null = null;
  resetWith: number | null = null;

  constructor(
    private readonly outgoing: Pipe,
    private readonly incoming: Pipe,
    private readonly owner: MemoryConnection
  ) {}

  async send(data: Uint8Array): Promise<void> {
    this.owner.assertOpen();
    if (this.stoppedWith !== null) {
      throw new PeerStreamClosedError(this.stoppedWith, 'stopped');
    }
    this.outgoing.push(data);
  }

  async read(limit: number): Promise<Uint8Array | null> {
    return this.incoming.take(limit);
  }

  async readExact(size: number): Promise<Uint8Array> {
    const parts: Uint8Array[] = [];
    let have = 0;
    while (have < size) {
      const part = await this.incoming.take(size - have);
      if (part === null) {
        throw new ProtocolError('stream ended before the expected size');
      }
      parts.push(part);
      have += part.length;
    }
    const out = new Uint8Array(size);
    let offset = 0;
    for (const part of parts) {
      out.set(part, offset);
      offset += part.length;
    }
    return out;
  }

  async finish(): Promise<void> {
    this.outgoing.end();
  }

  async reset(code: number): Promise<void> {
    this.resetWith = code;
    this.outgoing.fail(new PeerStreamClosedError(code, 'reset'));
  }

  async stop(code: number): Promise<void> {
    this.incoming.fail(new PeerStreamClosedError(code, 'stopped'));
    this.peerStream?.markStopped(code);
  }

  peerStream: MemoryStream | null = null;

  markStopped(code: number): void {
    this.stoppedWith = code;
  }

  breakWith(error: Error): void {
    this.incoming.fail(error);
    this.outgoing.fail(error);
  }
}

export class MemoryConnection implements PeerConnection {
  peer: MemoryConnection | null = null;
  closeInfo: { code: number; reason: string } | null = null;
  readonly streams: MemoryStream[] = [];
  private incomingStreams: MemoryStream[] = [];
  private acceptors: (() => void)[] = [];
  private closedWaiters: ((info: { code: number; reason: string }) => void)[] =
    [];

  constructor(readonly remoteNodeId: string) {}

  assertOpen(): void {
    if (this.closeInfo !== null) {
      throw new PeerUnavailableError('connection is closed');
    }
  }

  async openStream(): Promise<PeerStream> {
    this.assertOpen();
    const peer = this.peer as MemoryConnection;
    peer.assertOpen();
    const forward = new Pipe();
    const backward = new Pipe();
    const mine = new MemoryStream(forward, backward, this);
    const theirs = new MemoryStream(backward, forward, peer);
    mine.peerStream = theirs;
    theirs.peerStream = mine;
    this.streams.push(mine);
    peer.streams.push(theirs);
    peer.incomingStreams.push(theirs);
    for (const acceptor of peer.acceptors.splice(0)) {
      acceptor();
    }
    return mine;
  }

  /** Server side: the next stream that the dialer opened. */
  async acceptStream(): Promise<PeerStream> {
    for (;;) {
      const next = this.incomingStreams.shift();
      if (next !== undefined) {
        return next;
      }
      this.assertOpen();
      await new Promise<void>((resolve) => this.acceptors.push(resolve));
    }
  }

  markClosed(info: { code: number; reason: string }): void {
    if (this.closeInfo !== null) {
      return;
    }
    this.closeInfo = info;
    const error = new PeerUnavailableError('connection is closed');
    for (const stream of this.streams) {
      stream.breakWith(error);
    }
    for (const acceptor of this.acceptors.splice(0)) {
      acceptor();
    }
    for (const waiter of this.closedWaiters.splice(0)) {
      waiter(info);
    }
  }

  async close(code: number, reason: string): Promise<void> {
    const info = { code, reason };
    this.markClosed(info);
    this.peer?.markClosed(info);
  }

  closed(): Promise<{ code: number; reason: string }> {
    if (this.closeInfo !== null) {
      return Promise.resolve(this.closeInfo);
    }
    return new Promise((resolve) => this.closedWaiters.push(resolve));
  }
}

export type ServerHandler = (
  connection: MemoryConnection,
  alpn: Uint8Array
) => void;

/** An in-process network for tests: servers that tests script, and light member endpoints. */
export class MemoryNetwork {
  private servers = new Map<string, ServerHandler>();
  readonly dials: { nodeId: string; alpn: string }[] = [];
  readonly clients: string[] = [];

  /** Make a node that accepts connections; its handler gets each server-side connection. */
  serve(nodeId: string, handler: ServerHandler): PeerAddress {
    this.servers.set(nodeId, handler);
    return { nodeId, relayUrl: null, directAddresses: ['127.0.0.1:1'] };
  }

  stopServing(nodeId: string): void {
    this.servers.delete(nodeId);
  }

  connect(
    from: string,
    address: PeerAddress,
    alpn: Uint8Array
  ): MemoryConnection {
    this.dials.push({
      nodeId: address.nodeId,
      alpn: new TextDecoder().decode(alpn),
    });
    const handler = this.servers.get(address.nodeId);
    if (handler === undefined) {
      throw new PeerUnavailableError('peer is not reachable');
    }
    const client = new MemoryConnection(address.nodeId);
    const server = new MemoryConnection(from);
    client.peer = server;
    server.peer = client;
    handler(server, alpn);
    return client;
  }

  transport(): PeerTransport {
    return {
      name: 'memory',
      bind: async ({ secretKey }) => {
        const nodeId = nodeIdOf(secretKey);
        this.clients.push(nodeId);
        const connections: MemoryConnection[] = [];
        const endpoint: PeerEndpoint = {
          nodeId,
          address: () => ({ nodeId, relayUrl: null, directAddresses: [] }),
          connect: async (address, alpn) => {
            const connection = this.connect(nodeId, address, alpn);
            connections.push(connection);
            return connection;
          },
          close: async () => {
            for (const connection of connections) {
              await connection.close(1001, 'endpoint closed');
            }
          },
        };
        return endpoint;
      },
    };
  }
}
