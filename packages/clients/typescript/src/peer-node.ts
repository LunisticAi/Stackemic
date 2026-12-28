import { CLOSE_ABNORMAL, closeText, parseCloseText } from './peer/framing.js';
import {
  PeerStreamClosedError,
  PeerUnavailableError,
  ProtocolError,
} from './peer/errors.js';
import { utf8 } from './peer/bytes.js';
import { nodeIdOf } from './peer/identity.js';
import { waitOnline } from './peer/online.js';
import type {
  PeerAddress,
  PeerConnection,
  PeerEndpoint,
  PeerStream,
  PeerTransport,
} from './peer/transport.js';

export * from './peer.js';

type Iroh = typeof import('@number0/iroh');
type IrohEndpoint = import('@number0/iroh').Endpoint;
type IrohConnection = import('@number0/iroh').Connection;
type IrohBiStream = import('@number0/iroh').BiStream;

const MAX_BI_STREAMS = 128n;

export interface IrohNodeOptions {
  /** HTTPS URLs of self-hosted `iroh-relay` servers. */
  relays?: string[];
  /** A local socket address, for direct tests without a relay. */
  bindAddress?: string;
  /** Accept `http://` relay URLs: tests and closed networks only. */
  allowInsecureRelays?: boolean;
}

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error);

/** The code in an error text such as "stream reset by peer: 4004", or null. */
function streamCode(error: unknown): number | null {
  const match = /(?:error code|code|reset|stopped)\D{0,12}(\d+)/i.exec(
    messageOf(error)
  );
  return match ? Number(match[1]) : null;
}

function streamError(error: unknown): Error {
  if (
    error instanceof PeerStreamClosedError ||
    error instanceof ProtocolError
  ) {
    return error;
  }
  const code = streamCode(error);
  return code === null
    ? new PeerUnavailableError(`stream failed: ${messageOf(error)}`)
    : new PeerStreamClosedError(code, messageOf(error));
}

class NodeStream implements PeerStream {
  constructor(private readonly pair: IrohBiStream) {}

  async send(data: Uint8Array): Promise<void> {
    try {
      await this.pair.send.writeAll(Array.from(data));
    } catch (error) {
      throw streamError(error);
    }
  }

  async read(limit: number): Promise<Uint8Array | null> {
    try {
      const bytes = await this.pair.recv.read(limit);
      return bytes.length === 0 ? null : Uint8Array.from(bytes);
    } catch (error) {
      throw streamError(error);
    }
  }

  async readExact(size: number): Promise<Uint8Array> {
    try {
      return Uint8Array.from(await this.pair.recv.readExact(size));
    } catch (error) {
      const text = messageOf(error);
      if (
        /closed|finished|end of stream|early eof/i.test(text) &&
        streamCode(error) === null
      ) {
        throw new ProtocolError('stream ended before the expected size');
      }
      throw streamError(error);
    }
  }

  async finish(): Promise<void> {
    await this.pair.send.finish();
  }

  async reset(code: number): Promise<void> {
    await this.pair.send.reset(BigInt(code));
  }

  async stop(code: number): Promise<void> {
    await this.pair.recv.stop(BigInt(code));
  }
}

class NodeConnection implements PeerConnection {
  readonly remoteNodeId: string;
  private local: { code: number; reason: string } | null = null;

  constructor(private readonly connection: IrohConnection) {
    this.remoteNodeId = connection.remoteId().toString();
    connection.setMaxConcurrentBiStreams(MAX_BI_STREAMS);
  }

  async openStream(): Promise<PeerStream> {
    try {
      return new NodeStream(await this.connection.openBi());
    } catch (error) {
      throw new PeerUnavailableError(`open stream failed: ${messageOf(error)}`);
    }
  }

  async close(code: number, reason: string): Promise<void> {
    this.local ??= { code, reason };
    this.connection.close(
      BigInt(code),
      Array.from(utf8(closeText(code, reason)))
    );
  }

  async closed(): Promise<{ code: number; reason: string }> {
    let text: string;
    try {
      text = await this.connection.closed();
    } catch (error) {
      text = messageOf(error);
    }
    return this.local ?? closeOf(this.connection.closeReason() ?? text);
  }
}

/**
 * The close of a connection. The binding words an application close as
 * "closed by peer: <reason> (code <n>)": the reason is the close text that the peer sent.
 */
export function closeOf(text: string): { code: number; reason: string } {
  const wrapped = /^closed by peer: (.*) \(code (\d+)\)$/s.exec(text);
  if (wrapped === null) {
    return parseCloseText(text) ?? { code: CLOSE_ABNORMAL, reason: text };
  }
  return (
    parseCloseText(wrapped[1]) ?? {
      code: Number(wrapped[2]),
      reason: wrapped[1],
    }
  );
}

class NodeEndpoint implements PeerEndpoint {
  readonly nodeId: string;
  private stopped = false;

  constructor(
    private readonly iroh: Iroh,
    private readonly endpoint: IrohEndpoint,
    private readonly relays: string[]
  ) {
    this.nodeId = endpoint.id().toString();
    void this.refuseIncoming();
  }

  /** A light member serves nothing: every incoming connection is refused. */
  private async refuseIncoming(): Promise<void> {
    while (!this.stopped) {
      try {
        const incoming = await this.endpoint.acceptNext();
        if (incoming === null) {
          return;
        }
        await incoming.refuse().catch(() => undefined);
      } catch {
        return;
      }
    }
  }

  address(): PeerAddress {
    const addr = this.endpoint.addr();
    return {
      nodeId: this.nodeId,
      relayUrl: addr.relayUrl() ?? this.relays[0] ?? null,
      directAddresses: addr.directAddresses(),
    };
  }

  async connect(
    address: PeerAddress,
    alpn: Uint8Array
  ): Promise<PeerConnection> {
    const { EndpointAddr, EndpointId } = this.iroh;
    try {
      const target = new EndpointAddr(
        EndpointId.fromString(address.nodeId),
        address.relayUrl,
        address.directAddresses
      );
      return new NodeConnection(
        await this.endpoint.connect(target, Array.from(alpn))
      );
    } catch (error) {
      throw new PeerUnavailableError(`connect failed: ${messageOf(error)}`);
    }
  }

  async close(): Promise<void> {
    this.stopped = true;
    await this.endpoint.close();
  }
}

async function loadIroh(): Promise<Iroh> {
  try {
    return await import('@number0/iroh');
  } catch (error) {
    throw new PeerUnavailableError(
      `@number0/iroh is not installed: ${messageOf(error)}`
    );
  }
}

/** The Node.js transport: Iroh through the `@number0/iroh` binding. */
export function irohNodeTransport(
  options: IrohNodeOptions = {}
): PeerTransport {
  const relays = [...(options.relays ?? [])];
  const schemes = options.allowInsecureRelays
    ? ['https://', 'http://']
    : ['https://'];
  for (const relay of relays) {
    if (
      typeof relay !== 'string' ||
      !schemes.some((scheme) => relay.startsWith(scheme))
    ) {
      throw new ProtocolError(
        `iroh relay must be an ${schemes.join(' or ')} URL: ${JSON.stringify(relay)}`
      );
    }
  }
  if (relays.length === 0 && options.bindAddress === undefined) {
    throw new ProtocolError(
      'Iroh needs at least one relay, or bindAddress for local testing'
    );
  }
  return {
    name: 'iroh',
    async bind({ secretKey, alpns }) {
      const iroh = await loadIroh();
      const builder = iroh.Endpoint.builder();
      builder.applyMinimal();
      builder.secretKey(Array.from(secretKey));
      builder.relayMode(
        relays.length > 0
          ? iroh.RelayMode.customFromUrls(relays)
          : iroh.RelayMode.disabled()
      );
      builder.alpns(alpns.map((alpn) => Array.from(alpn)));
      if (options.bindAddress !== undefined) {
        builder.bindAddr(options.bindAddress);
      }
      let endpoint: IrohEndpoint;
      try {
        endpoint = await builder.bind();
      } catch (error) {
        throw new PeerUnavailableError(`iroh bind failed: ${messageOf(error)}`);
      }
      if (relays.length > 0) {
        await waitOnline(endpoint);
      }
      if (nodeIdOf(secretKey) !== endpoint.id().toString()) {
        await endpoint.close();
        throw new ProtocolError(
          'iroh endpoint id does not match the secret key'
        );
      }
      return new NodeEndpoint(iroh, endpoint, relays);
    },
  };
}
