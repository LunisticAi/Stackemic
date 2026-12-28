import {
  PeerStreamClosedError,
  PeerUnavailableError,
  ProtocolError,
} from './peer/errors.js';
import { CLOSE_ABNORMAL, closeText, parseCloseText } from './peer/framing.js';
import { utf8 } from './peer/bytes.js';
import { waitOnline } from './peer/online.js';
import type {
  PeerAddress,
  PeerConnection,
  PeerEndpoint,
  PeerStream,
  PeerTransport,
} from './peer/transport.js';

export * from './peer.js';

interface WasmStream {
  write_all(data: Uint8Array): Promise<void>;
  read(limit: number): Promise<Uint8Array | undefined>;
  read_exact(size: number): Promise<Uint8Array>;
  finish(): Promise<void>;
  reset(code: number): Promise<void>;
  stop(code: number): Promise<void>;
}

interface WasmConnection {
  remote_node_id(): string;
  open_stream(): Promise<WasmStream>;
  close(code: number, reason: Uint8Array): void;
  closed(): Promise<{ code: number; reason: string }>;
}

interface WasmEndpoint {
  node_id(): string;
  address(): {
    node_id: string;
    relay_url: string | null;
    direct_addresses: string[];
  };
  connect(
    nodeId: string,
    relayUrl: string | undefined,
    directAddresses: string[],
    alpn: Uint8Array
  ): Promise<WasmConnection>;
  online(): Promise<void>;
  close(): Promise<void>;
}

/** The module `@stackemic/typescript/wasm`, which `wasm-pack` builds from `native/iroh-wasm`. */
export interface IrohWasmModule {
  default(input?: unknown): Promise<unknown>;
  WasmEndpoint: {
    bind(
      secretKey: Uint8Array,
      alpns: Uint8Array[],
      relays: string[]
    ): Promise<WasmEndpoint>;
  };
}

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error);

function streamError(error: unknown): Error {
  const match = /(?:error code|code|reset|stopped)\D{0,12}(\d+)/i.exec(
    messageOf(error)
  );
  return match
    ? new PeerStreamClosedError(Number(match[1]), messageOf(error))
    : new PeerUnavailableError(`stream failed: ${messageOf(error)}`);
}

class BrowserStream implements PeerStream {
  constructor(private readonly stream: WasmStream) {}

  async send(data: Uint8Array): Promise<void> {
    try {
      await this.stream.write_all(data);
    } catch (error) {
      throw streamError(error);
    }
  }

  async read(limit: number): Promise<Uint8Array | null> {
    try {
      const data = await this.stream.read(limit);
      return data === undefined || data.length === 0 ? null : data;
    } catch (error) {
      throw streamError(error);
    }
  }

  async readExact(size: number): Promise<Uint8Array> {
    try {
      return await this.stream.read_exact(size);
    } catch (error) {
      if (/closed|finished|end of stream|early eof/i.test(messageOf(error))) {
        throw new ProtocolError('stream ended before the expected size');
      }
      throw streamError(error);
    }
  }

  async finish(): Promise<void> {
    await this.stream.finish();
  }

  async reset(code: number): Promise<void> {
    await this.stream.reset(code);
  }

  async stop(code: number): Promise<void> {
    await this.stream.stop(code);
  }
}

class BrowserConnection implements PeerConnection {
  readonly remoteNodeId: string;
  private local: { code: number; reason: string } | null = null;

  constructor(private readonly connection: WasmConnection) {
    this.remoteNodeId = connection.remote_node_id();
  }

  async openStream(): Promise<PeerStream> {
    try {
      return new BrowserStream(await this.connection.open_stream());
    } catch (error) {
      throw new PeerUnavailableError(`open stream failed: ${messageOf(error)}`);
    }
  }

  async close(code: number, reason: string): Promise<void> {
    this.local ??= { code, reason };
    this.connection.close(code, utf8(closeText(code, reason)));
  }

  async closed(): Promise<{ code: number; reason: string }> {
    const ended = await this.connection.closed();
    return (
      this.local ??
      parseCloseText(ended.reason) ?? {
        code: ended.code || CLOSE_ABNORMAL,
        reason: ended.reason,
      }
    );
  }
}

class BrowserEndpoint implements PeerEndpoint {
  readonly nodeId: string;

  constructor(private readonly endpoint: WasmEndpoint) {
    this.nodeId = endpoint.node_id();
  }

  address(): PeerAddress {
    const address = this.endpoint.address();
    return {
      nodeId: address.node_id,
      relayUrl: address.relay_url,
      directAddresses: [...address.direct_addresses],
    };
  }

  async connect(
    address: PeerAddress,
    alpn: Uint8Array
  ): Promise<PeerConnection> {
    try {
      return new BrowserConnection(
        await this.endpoint.connect(
          address.nodeId,
          address.relayUrl ?? undefined,
          address.directAddresses,
          alpn
        )
      );
    } catch (error) {
      throw new PeerUnavailableError(`connect failed: ${messageOf(error)}`);
    }
  }

  async close(): Promise<void> {
    await this.endpoint.close();
  }
}

export interface IrohBrowserOptions {
  /** HTTPS or WSS-capable URLs of the relays that the browser reaches. */
  relays: string[];
  /**
   * The WebAssembly module: `import * as iroh from '@stackemic/typescript/wasm'`. The host imports
   * it, so that its bundler finds the module and its `.wasm` file.
   */
  module: IrohWasmModule;
}

/** The browser transport: Iroh compiled to WebAssembly, through relays only. */
export function irohBrowserTransport(
  options: IrohBrowserOptions
): PeerTransport {
  if (options.relays.length === 0) {
    throw new ProtocolError('the browser needs at least one relay');
  }
  const { module, relays } = options;
  if (!module) {
    throw new ProtocolError(
      "the browser transport needs the module of '@stackemic/typescript/wasm'"
    );
  }
  return {
    name: 'iroh-wasm',
    async bind({ secretKey, alpns }) {
      await module.default();
      let endpoint: WasmEndpoint;
      try {
        endpoint = await module.WasmEndpoint.bind(secretKey, alpns, relays);
      } catch (error) {
        throw new PeerUnavailableError(`iroh bind failed: ${messageOf(error)}`);
      }
      await waitOnline(endpoint);
      return new BrowserEndpoint(endpoint);
    },
  };
}
