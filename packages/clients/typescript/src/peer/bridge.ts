import {
  PeerStreamClosedError,
  PeerUnavailableError,
  ProtocolError,
} from './errors.js';
import { CLOSE_ABNORMAL, closeText, parseCloseText } from './framing.js';
import type {
  PeerAddress,
  PeerConnection,
  PeerEndpoint,
  PeerStream,
  PeerTransport,
} from './transport.js';

/**
 * What a mobile host implements on iroh-ffi. Connections and streams are named by string IDs
 * that the host chooses. The host must refuse every incoming connection, and send
 * `reasonText` as the QUIC close reason without change.
 */
export interface NativeBridge {
  bind(options: {
    secretKey: Uint8Array;
    alpns: Uint8Array[];
    relays: string[];
  }): Promise<{ nodeId: string; address: PeerAddress }>;
  /** Dial a peer. Returns the connection ID. */
  connect(address: PeerAddress, alpn: Uint8Array): Promise<string>;
  /** Open a stream on a connection. Returns the stream ID. */
  openStream(connectionId: string): Promise<string>;
  write(streamId: string, data: Uint8Array): Promise<void>;
  /** Up to `limit` bytes, or `null` when the peer finished the stream. */
  read(streamId: string, limit: number): Promise<Uint8Array | null>;
  finish(streamId: string): Promise<void>;
  /**
   * Abort sending. It must not wait for a pending `write`: an iroh-ffi stream holds one lock for
   * the whole write, so cancel the pending write first. That write then fails.
   */
  reset(streamId: string, code: number): Promise<void>;
  /** Refuse further data. It must not wait for a pending `read`: cancel that read first. */
  stop(streamId: string, code: number): Promise<void>;
  closeConnection(
    connectionId: string,
    code: number,
    reasonText: string
  ): Promise<void>;
  /** Resolves when the connection ends, with the QUIC code and the reason text. */
  connectionClosed(
    connectionId: string
  ): Promise<{ code: number; reasonText: string }>;
  closeEndpoint(): Promise<void>;
}

/**
 * A host that fails a stream with a reset or a stop code throws an error with a numeric `code`.
 * Any other failure is a lost connection.
 */
function streamError(error: unknown): Error {
  if (
    error instanceof PeerStreamClosedError ||
    error instanceof ProtocolError
  ) {
    return error;
  }
  const code = (error as { code?: unknown } | null)?.code;
  const text = error instanceof Error ? error.message : String(error);
  return typeof code === 'number'
    ? new PeerStreamClosedError(code, text)
    : new PeerUnavailableError(`stream failed: ${text}`);
}

class BridgeStream implements PeerStream {
  constructor(
    private readonly bridge: NativeBridge,
    private readonly id: string
  ) {}

  async send(data: Uint8Array): Promise<void> {
    try {
      await this.bridge.write(this.id, data);
    } catch (error) {
      throw streamError(error);
    }
  }

  async read(limit: number): Promise<Uint8Array | null> {
    try {
      const data = await this.bridge.read(this.id, limit);
      return data === null || data.length === 0 ? null : data;
    } catch (error) {
      throw streamError(error);
    }
  }

  async readExact(size: number): Promise<Uint8Array> {
    const out = new Uint8Array(size);
    let have = 0;
    while (have < size) {
      const part = await this.read(size - have);
      if (part === null) {
        throw new ProtocolError('stream ended before the expected size');
      }
      out.set(part, have);
      have += part.length;
    }
    return out;
  }

  async finish(): Promise<void> {
    await this.bridge.finish(this.id);
  }

  async reset(code: number): Promise<void> {
    await this.bridge.reset(this.id, code);
  }

  async stop(code: number): Promise<void> {
    await this.bridge.stop(this.id, code);
  }
}

class BridgeConnection implements PeerConnection {
  private local: { code: number; reason: string } | null = null;

  constructor(
    private readonly bridge: NativeBridge,
    private readonly id: string,
    readonly remoteNodeId: string
  ) {}

  async openStream(): Promise<PeerStream> {
    try {
      return new BridgeStream(
        this.bridge,
        await this.bridge.openStream(this.id)
      );
    } catch (error) {
      throw new PeerUnavailableError(
        `open stream failed: ${error instanceof Error ? error.message : String(error)}`
      );
    }
  }

  async close(code: number, reason: string): Promise<void> {
    this.local ??= { code, reason };
    await this.bridge.closeConnection(this.id, code, closeText(code, reason));
  }

  async closed(): Promise<{ code: number; reason: string }> {
    let result: { code: number; reasonText: string };
    try {
      result = await this.bridge.connectionClosed(this.id);
    } catch (error) {
      return (
        this.local ?? {
          code: CLOSE_ABNORMAL,
          reason: error instanceof Error ? error.message : String(error),
        }
      );
    }
    return (
      this.local ??
      parseCloseText(result.reasonText) ?? {
        code: result.code,
        reason: result.reasonText,
      }
    );
  }
}

class BridgeEndpoint implements PeerEndpoint {
  constructor(
    private readonly bridge: NativeBridge,
    readonly nodeId: string,
    private readonly bound: PeerAddress
  ) {}

  address(): PeerAddress {
    return { ...this.bound, directAddresses: [...this.bound.directAddresses] };
  }

  async connect(
    address: PeerAddress,
    alpn: Uint8Array
  ): Promise<PeerConnection> {
    try {
      const id = await this.bridge.connect(address, alpn);
      return new BridgeConnection(this.bridge, id, address.nodeId);
    } catch (error) {
      throw new PeerUnavailableError(
        `connect failed: ${error instanceof Error ? error.message : String(error)}`
      );
    }
  }

  async close(): Promise<void> {
    await this.bridge.closeEndpoint();
  }
}

/** A transport over the bridge that a mobile host provides. */
export function bridgeTransport(
  bridge: NativeBridge,
  options: { relays?: string[] } = {}
): PeerTransport {
  const relays = [...(options.relays ?? [])];
  return {
    name: 'native-bridge',
    async bind({ secretKey, alpns }) {
      const { nodeId, address } = await bridge.bind({
        secretKey,
        alpns,
        relays,
      });
      return new BridgeEndpoint(bridge, nodeId, address);
    },
  };
}
