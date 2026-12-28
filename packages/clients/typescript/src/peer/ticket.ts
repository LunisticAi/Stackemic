import { fromBase64Url, fromUtf8 } from './bytes.js';
import { ProtocolError } from './errors.js';
import { addressFromWire, isNodeId, type PeerAddress } from './transport.js';

export const TICKET_PREFIX = 'stkn1.';

export interface InviteTicket {
  network: string;
  admin: PeerAddress;
  secret: Uint8Array;
}

/**
 * The relays that a browser can reach: https only, unless `allowInsecure`. A stored member gives them
 * too: `relaysOf({ admin: state.adminAddress })`.
 */
export function relaysOf(
  ticket: Pick<InviteTicket, 'admin'>,
  options: { allowInsecure?: boolean } = {}
): string[] {
  const relay = ticket.admin.relayUrl;
  if (
    relay !== null &&
    (relay.startsWith('https://') ||
      (options.allowInsecure === true && relay.startsWith('http://')))
  ) {
    return [relay];
  }
  throw new ProtocolError(
    'the invite ticket names no relay that a browser can reach: the admin needs Iroh(relays=...) with an https relay'
  );
}

/** Decode an invite ticket (`stkn1.` and base64url JSON), as Python `InviteTicket.decode` does. */
export function decodeTicket(text: string): InviteTicket {
  if (typeof text !== 'string' || !text.startsWith(TICKET_PREFIX)) {
    throw new ProtocolError('invite ticket has an unknown prefix');
  }
  try {
    const body = JSON.parse(
      fromUtf8(fromBase64Url(text.slice(TICKET_PREFIX.length)))
    ) as Record<string, unknown>;
    if (!isNodeId(body.network) || typeof body.secret !== 'string') {
      throw new Error('malformed');
    }
    return {
      network: body.network,
      admin: addressFromWire(body.admin),
      secret: fromBase64Url(body.secret),
    };
  } catch {
    throw new ProtocolError('invite ticket is malformed');
  }
}
