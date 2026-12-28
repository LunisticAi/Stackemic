import type { Connection, Endpoint, BiStream } from '@number0/iroh';

import type { NativeBridge } from '../../src/peer/bridge.js';
import { nodeIdOf } from '../../src/peer/identity.js';
import type { PeerAddress } from '../../src/peer/transport.js';

/** The reason that the peer sent: the binding words it "closed by peer: <reason> (code <n>)". */
function reasonOf(text: string): string {
  return /^closed by peer: (.*) \(code \d+\)$/s.exec(text)?.[1] ?? text;
}

function withCode(error: unknown): Error {
  const text = error instanceof Error ? error.message : String(error);
  const match = /(?:error code|code|reset|stopped)\D{0,12}(\d+)/i.exec(text);
  const failure = new Error(text) as Error & { code?: number };
  if (match) {
    failure.code = Number(match[1]);
  }
  return failure;
}

/** A `NativeBridge` over `@number0/iroh`: the Node fake of a mobile host. */
export function nodeBridge(): NativeBridge {
  let endpoint: Endpoint | null = null;
  let counter = 0;
  const connections = new Map<string, Connection>();
  const streams = new Map<string, BiStream>();
  const closes = new Map<string, { code: number; reasonText: string }>();
  const next = (kind: string) => `${kind}-${++counter}`;
  const connection = (id: string) => {
    const found = connections.get(id);
    if (found === undefined) {
      throw new Error(`unknown connection ${id}`);
    }
    return found;
  };
  const stream = (id: string) => {
    const found = streams.get(id);
    if (found === undefined) {
      throw new Error(`unknown stream ${id}`);
    }
    return found;
  };
  return {
    async bind({ secretKey, alpns, relays }) {
      const iroh = await import('@number0/iroh');
      const builder = iroh.Endpoint.builder();
      builder.applyMinimal();
      builder.secretKey(Array.from(secretKey));
      builder.relayMode(
        relays.length > 0
          ? iroh.RelayMode.customFromUrls(relays)
          : iroh.RelayMode.disabled()
      );
      builder.alpns(alpns.map((alpn) => Array.from(alpn)));
      builder.bindAddr('127.0.0.1:0');
      endpoint = await builder.bind();
      const nodeId = nodeIdOf(secretKey);
      const address: PeerAddress = {
        nodeId,
        relayUrl: null,
        directAddresses: endpoint.boundSockets(),
      };
      const bound = endpoint;
      void (async () => {
        for (;;) {
          const incoming = await bound.acceptNext().catch(() => null);
          if (incoming === null) {
            return;
          }
          await incoming.refuse().catch(() => undefined);
        }
      })();
      return { nodeId, address };
    },
    async connect(address, alpn) {
      const iroh = await import('@number0/iroh');
      const target = new iroh.EndpointAddr(
        iroh.EndpointId.fromString(address.nodeId),
        address.relayUrl,
        address.directAddresses
      );
      const opened = await (endpoint as Endpoint).connect(
        target,
        Array.from(alpn)
      );
      const id = next('connection');
      connections.set(id, opened);
      void opened.closed().then(
        (text) =>
          closes.set(id, {
            code: Number(
              /\(code (\d+)\)$/.exec(opened.closeReason() ?? text)?.[1] ?? 0
            ),
            reasonText: reasonOf(opened.closeReason() ?? text),
          }),
        () => closes.set(id, { code: 0, reasonText: 'lost' })
      );
      return id;
    },
    async openStream(connectionId) {
      const pair = await connection(connectionId).openBi();
      const id = next('stream');
      streams.set(id, pair);
      return id;
    },
    async write(streamId, data) {
      try {
        await stream(streamId).send.writeAll(Array.from(data));
      } catch (error) {
        throw withCode(error);
      }
    },
    async read(streamId, limit) {
      try {
        const bytes = await stream(streamId).recv.read(limit);
        return bytes.length === 0 ? null : Uint8Array.from(bytes);
      } catch (error) {
        throw withCode(error);
      }
    },
    async finish(streamId) {
      await stream(streamId).send.finish();
    },
    async reset(streamId, code) {
      await stream(streamId).send.reset(BigInt(code));
    },
    async stop(streamId, code) {
      await stream(streamId).recv.stop(BigInt(code));
    },
    async closeConnection(connectionId, code, reasonText) {
      connection(connectionId).close(
        BigInt(code),
        Array.from(new TextEncoder().encode(reasonText))
      );
    },
    async connectionClosed(connectionId) {
      const opened = connection(connectionId);
      await opened.closed().catch(() => undefined);
      await new Promise((resolve) => setTimeout(resolve, 0));
      return closes.get(connectionId) ?? { code: 0, reasonText: 'closed' };
    },
    async closeEndpoint() {
      await endpoint?.close();
    },
  };
}
