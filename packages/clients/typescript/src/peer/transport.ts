import { ProtocolError } from './errors.js';

/** One bidirectional stream of a peer connection. */
export interface PeerStream {
  send(data: Uint8Array): Promise<void>;
  /** Up to `limit` bytes; `null` once the peer finished the stream. */
  read(limit: number): Promise<Uint8Array | null>;
  /** Exactly `size` bytes; throws `ProtocolError` if the stream ends first. */
  readExact(size: number): Promise<Uint8Array>;
  finish(): Promise<void>;
  /** Abort sending; the peer's reads throw `PeerStreamClosedError(code)`. */
  reset(code: number): Promise<void>;
  /** Refuse further data; the peer's sends throw `PeerStreamClosedError(code)`. */
  stop(code: number): Promise<void>;
}

export interface PeerConnection {
  readonly remoteNodeId: string;
  openStream(): Promise<PeerStream>;
  /** End the connection: the peer reads `code` and the close text `"<code> <reason>"`. */
  close(code: number, reason: string): Promise<void>;
  /** Resolves when the connection ends, with the code and the reason of the close. */
  closed(): Promise<{ code: number; reason: string }>;
}

export interface PeerEndpoint {
  readonly nodeId: string;
  address(): PeerAddress;
  connect(address: PeerAddress, alpn: Uint8Array): Promise<PeerConnection>;
  close(): Promise<void>;
}

/**
 * A transport binds one endpoint from a secret key. A light member never accepts a connection:
 * every incoming connection is refused (invariant I3).
 */
export interface PeerTransport {
  readonly name: string;
  bind(options: {
    secretKey: Uint8Array;
    alpns: Uint8Array[];
  }): Promise<PeerEndpoint>;
}

/** How to reach a node: its ID, its relay, and its direct addresses. */
export interface PeerAddress {
  nodeId: string;
  relayUrl: string | null;
  directAddresses: string[];
}

export const MAX_DIRECT_ADDRESSES = 32;
const NODE_ID = /^[0-9a-f]{64}$/;

export function isNodeId(value: unknown): value is string {
  return typeof value === 'string' && NODE_ID.test(value);
}

/** The wire form of an address (snake_case keys), as the Python peer writes it. */
export function addressToWire(address: PeerAddress): Record<string, unknown> {
  return {
    node_id: address.nodeId,
    relay_url: address.relayUrl,
    direct_addresses: [...address.directAddresses],
  };
}

export function addressFromWire(value: unknown): PeerAddress {
  const record = (
    typeof value === 'object' && value !== null ? value : {}
  ) as Record<string, unknown>;
  const relay = record.relay_url ?? null;
  const direct = record.direct_addresses ?? [];
  if (
    !isNodeId(record.node_id) ||
    (relay !== null && typeof relay !== 'string') ||
    !Array.isArray(direct) ||
    direct.length > MAX_DIRECT_ADDRESSES ||
    !direct.every((item) => typeof item === 'string')
  ) {
    throw new ProtocolError('peer address is malformed');
  }
  return {
    nodeId: record.node_id,
    relayUrl: relay,
    directAddresses: direct as string[],
  };
}
