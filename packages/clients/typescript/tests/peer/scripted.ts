import { ed25519 } from '@noble/curves/ed25519.js';

import { toBase64, toBase64Url } from '../../src/peer/bytes.js';
import { canonicalJson } from '../../src/peer/canonical.js';
import {
  parseCertificate,
  verifyCertificate,
  type Certificate,
} from '../../src/peer/certificate.js';
import {
  CertificateSupersededError,
  PeerCallError,
  PeerUnauthorizedError,
  ProtocolError,
} from '../../src/peer/errors.js';
import {
  decodeHead,
  encodeFrame,
  encodeHead,
  FRAME_BYTES,
  FrameReader,
} from '../../src/peer/framing.js';
import { newSecretKey, nodeIdOf } from '../../src/peer/identity.js';
import { ENVELOPE_VERSION } from '../../src/peer/protocol.js';
import type { PeerAddress, PeerStream } from '../../src/peer/transport.js';
import { addressToWire } from '../../src/peer/transport.js';
import { MemoryNetwork, type MemoryConnection } from './memory-transport.js';

const LIMIT = 1 << 20;

export function issueCertificate(options: {
  networkSecret: Uint8Array;
  node: string;
  application: string;
  permissions: string[];
  tenant?: string | null;
  nowMs: number;
  ttlMs: number;
  serial?: string;
}): string {
  const body = {
    v: 4,
    network: nodeIdOf(options.networkSecret),
    node: options.node,
    application: options.application,
    permissions: [...options.permissions].sort(),
    tenant: options.tenant ?? null,
    issued_at_ms: options.nowMs,
    expires_at_ms: options.nowMs + options.ttlMs,
    serial: options.serial ?? crypto.randomUUID(),
  };
  const signature = ed25519.sign(canonicalJson(body), options.networkSecret);
  return JSON.stringify({ body, signature: toBase64(signature) });
}

export interface ServerSession {
  /** The peer accepts streams on this connection and answers none of them. */
  silent?: boolean;
  connection: MemoryConnection;
  alpn: Uint8Array;
  certificate: Certificate | null;
  light: boolean;
}

export type OpHandler = (
  body: Record<string, unknown>,
  session: ServerSession
) => Promise<Record<string, unknown>> | Record<string, unknown>;

export type RouteHandler = (
  stream: PeerStream,
  payload: Record<string, unknown>,
  session: ServerSession
) => Promise<void>;

interface Grant {
  permissions: string[];
  tenant: string | null;
  ttlMs: number;
  labels: string[];
}

const encodeAnswer = (id: string, body: Record<string, unknown>) =>
  encodeFrame(
    FRAME_BYTES,
    canonicalJson({ v: ENVELOPE_VERSION, id, ok: true, body })
  );

const encodeErrorAnswer = (id: string, error: PeerCallError) =>
  encodeFrame(
    FRAME_BYTES,
    canonicalJson({
      v: ENVELOPE_VERSION,
      id,
      ok: false,
      error: { code: error.code, message: error.message, status: error.status },
    })
  );

/** A full member that a test scripts with the codec of the vectors. */
export class ScriptedMember {
  readonly secretKey = newSecretKey();
  readonly nodeId = nodeIdOf(this.secretKey);
  readonly address: PeerAddress;
  readonly ops = new Map<string, OpHandler>();
  readonly routes = new Map<string, RouteHandler>();
  readonly calls = new Map<
    string,
    (payload: Record<string, unknown>) => unknown
  >();
  readonly sessions: ServerSession[] = [];
  certificateJson: string;
  /** Change the hello answer, or throw to refuse the hello. */
  helloAnswer: (body: Record<string, unknown>) => Record<string, unknown> = (
    body
  ) => body;
  /** Close the connection (code and reason) right after the hello answer. */
  closeAfterHello: { code: number; reason: string } | null = null;
  readonly hellos: Record<string, unknown>[] = [];
  /** Routes that refuse as a WebSocket route does, with the HTTP status of the refusal. */
  readonly refuseRoutes = new Map<string, number>();
  /** The error code that a refused route answers with; the default is `websocket_refused`. */
  readonly refuseCodes = new Map<string, string>();

  constructor(
    readonly world: ScriptedWorld,
    readonly application: string
  ) {
    this.certificateJson = issueCertificate({
      networkSecret: world.networkSecret,
      node: this.nodeId,
      application,
      permissions: ['peer.use'],
      nowMs: world.now(),
      ttlMs: 3_600_000,
    });
    this.address = world.net.serve(this.nodeId, (connection, alpn) => {
      void this.serve(connection, alpn);
    });
    this.ops.set('network.hello', (body, session) => this.hello(body, session));
    this.ops.set('network.call', async (body) => {
      const route = String(body.route);
      const call = this.calls.get(route);
      if (call === undefined) {
        throw new PeerCallError('route_not_found', 'route is not exposed', 404);
      }
      return {
        data: await call((body.payload ?? {}) as Record<string, unknown>),
      };
    });
  }

  private hello(
    body: Record<string, unknown>,
    session: ServerSession
  ): Record<string, unknown> {
    this.hellos.push(body);
    if (body.member !== 'light' || body.purpose !== 'call') {
      throw new PeerUnauthorizedError(
        'a light member opens only call sessions'
      );
    }
    const certificate = parseCertificate(String(body.certificate));
    verifyCertificate(certificate, {
      network: this.world.networkId,
      nowMs: this.world.now(),
      revoked: this.world.revoked,
    });
    if (certificate.node !== session.connection.remoteNodeId) {
      throw new PeerUnauthorizedError(
        'certificate does not belong to the connected node'
      );
    }
    // Only the admin admits a superseded certificate, to renew it.
    if (this !== this.world.admin && this.world.isSuperseded(certificate)) {
      throw new CertificateSupersededError();
    }
    session.certificate = certificate;
    session.light = true;
    const answer = this.helloAnswer({
      purpose: 'call',
      member: 'full',
      certificate: this.certificateJson,
      application: this.application,
      address: addressToWire(this.address),
      labels: [],
      protocols: [10],
      stackemic_version: '0.3.0',
      application_version: '1.0.0',
      replication_digest: 'f'.repeat(64),
    });
    if (this.closeAfterHello !== null) {
      const { code, reason } = this.closeAfterHello;
      setTimeout(() => void session.connection.close(code, reason), 5);
    }
    return answer;
  }

  /** Close every open connection with a code, as a full member does on a revocation. */
  async closeAll(code: number, reason: string): Promise<void> {
    for (const session of this.sessions) {
      await session.connection.close(code, reason);
    }
  }

  /** Stop answering on the open connections, without a close. A new connection works. */
  fallSilent(): void {
    for (const session of this.sessions) {
      session.silent = true;
    }
  }

  private async serve(
    connection: MemoryConnection,
    alpn: Uint8Array
  ): Promise<void> {
    const session: ServerSession = {
      connection,
      alpn,
      certificate: null,
      light: false,
    };
    this.sessions.push(session);
    for (;;) {
      let stream: PeerStream;
      try {
        stream = await connection.acceptStream();
      } catch {
        return;
      }
      void this.handle(stream, session);
    }
  }

  private async handle(
    stream: PeerStream,
    session: ServerSession
  ): Promise<void> {
    const reader = new FrameReader(stream);
    try {
      const first = await reader.next(LIMIT);
      if (first === null) {
        return;
      }
      const head = decodeHead(first.payload);
      if (session.silent) {
        return;
      }
      if (head.kind === 'request') {
        await this.request(stream, reader, head, session);
      } else {
        await this.openStream(stream, head, session);
      }
    } catch {
      await stream.reset(1002).catch(() => undefined);
    }
  }

  private async request(
    stream: PeerStream,
    reader: FrameReader,
    head: Record<string, unknown>,
    session: ServerSession
  ): Promise<void> {
    const id = String(head.id);
    const frame = await reader.next(LIMIT);
    if (frame === null) {
      throw new ProtocolError('request is malformed');
    }
    const body = JSON.parse(new TextDecoder().decode(frame.payload)) as Record<
      string,
      unknown
    >;
    try {
      const op = String(head.op);
      const handler = this.ops.get(op);
      if (handler === undefined) {
        throw new PeerCallError('unknown_operation', 'unknown operation', 404);
      }
      if (
        op !== 'network.hello' &&
        op !== 'join.request' &&
        session.certificate === null
      ) {
        throw new PeerUnauthorizedError(
          'hello is required before this operation'
        );
      }
      if (
        op !== 'network.hello' &&
        op !== 'network.renew' &&
        this.world.isSuperseded(session.certificate)
      ) {
        throw new CertificateSupersededError();
      }
      await stream.send(encodeAnswer(id, await handler(body, session)));
    } catch (error) {
      const failure =
        error instanceof PeerCallError
          ? error
          : new PeerCallError('internal_error', 'internal error', 500);
      await stream.send(encodeErrorAnswer(id, failure));
    }
    await stream.finish();
  }

  private async openStream(
    stream: PeerStream,
    head: Record<string, unknown>,
    session: ServerSession
  ): Promise<void> {
    const id = String(head.id);
    if (this.world.isSuperseded(session.certificate)) {
      const { code, message, status } = new CertificateSupersededError();
      await stream.send(
        encodeHead({
          v: ENVELOPE_VERSION,
          id,
          ok: false,
          error: { code, message, status },
        })
      );
      await stream.finish();
      return;
    }
    const refusal = this.refuseRoutes.get(String(head.route));
    if (refusal !== undefined) {
      await stream.send(
        encodeHead({
          v: ENVELOPE_VERSION,
          id,
          ok: false,
          error: {
            code:
              this.refuseCodes.get(String(head.route)) ?? 'websocket_refused',
            message: 'refused',
            status: refusal,
          },
        })
      );
      await stream.finish();
      return;
    }
    const route = this.routes.get(String(head.route));
    if (
      head.kind !== 'stream' ||
      route === undefined ||
      session.certificate === null
    ) {
      const error = new PeerUnauthorizedError(
        'a light member opens only route streams'
      );
      await stream.send(
        encodeHead({
          v: ENVELOPE_VERSION,
          id,
          ok: false,
          error: {
            code: error.code,
            message: error.message,
            status: error.status,
          },
        })
      );
      await stream.finish();
      return;
    }
    await stream.send(encodeHead({ v: ENVELOPE_VERSION, id, ok: true }));
    await route(
      stream,
      (head.payload ?? {}) as Record<string, unknown>,
      session
    );
  }
}

/** A network key, a clock, an admin, and the tickets that the admin issued. */
export class ScriptedWorld {
  readonly net = new MemoryNetwork();
  readonly networkSecret = newSecretKey();
  readonly networkId = nodeIdOf(this.networkSecret);
  readonly revoked: string[] = [];
  readonly grants = new Map<string, Grant>();
  offsetMs = 0;
  readonly admin: ScriptedMember;
  readonly members: ScriptedMember[] = [];

  constructor(readonly application = 'app') {
    this.admin = this.addMember();
    this.installAdminOperations();
  }

  now = (): number => Date.now() + this.offsetMs;

  /** The cut-off of each node: an older certificate of the node is superseded. */
  readonly cutoffs = new Map<string, number>();
  /** How many certificates the admin renewed. */
  renewals = 0;

  /** Change the roles of a node, as `stackemic network grant` does. */
  changeRoles(nodeId: string): void {
    this.offsetMs += 10;
    this.cutoffs.set(nodeId, this.now());
  }

  isSuperseded(certificate: Certificate | null): boolean {
    if (certificate === null) return false;
    return certificate.issuedAtMs < (this.cutoffs.get(certificate.node) ?? 0);
  }

  addMember(): ScriptedMember {
    const member = new ScriptedMember(this, this.application);
    member.ops.set('network.members', () => ({ members: this.rows() }));
    this.members.push(member);
    return member;
  }

  /** An invite ticket for a light member of this world. */
  invite(grant: Partial<Grant> = {}): string {
    const secret = crypto.getRandomValues(new Uint8Array(32));
    this.grants.set(toBase64(secret), {
      permissions: grant.permissions ?? ['peer.use'],
      tenant: grant.tenant ?? null,
      ttlMs: grant.ttlMs ?? 60_000,
      labels: grant.labels ?? [],
    });
    const body = {
      network: this.networkId,
      admin: addressToWire(this.admin.address),
      secret: toBase64Url(secret),
    };
    return `stkn1.${toBase64Url(canonicalJson(body))}`;
  }

  private rows(): Record<string, unknown>[] {
    return this.members.map((member) => ({
      node_id: member.nodeId,
      address: addressToWire(member.address),
      application: member.application,
      permissions: ['peer.use'],
      state: 'connected',
    }));
  }

  private installAdminOperations(): void {
    const admin = this.admin;
    admin.ops.set('join.request', (body, session) => {
      const grant = this.grants.get(String(body.secret));
      if (grant === undefined) {
        throw new PeerCallError(
          'membership_invalid',
          'invite is invalid, used, or expired.',
          403
        );
      }
      if (body.member !== 'light' && body.member !== 'full') {
        throw new PeerCallError(
          'membership_invalid',
          'join request is malformed.',
          403
        );
      }
      this.grants.delete(String(body.secret));
      const certificate = issueCertificate({
        networkSecret: this.networkSecret,
        node: session.connection.remoteNodeId,
        application: String(body.application),
        permissions: grant.permissions,
        tenant: grant.tenant,
        nowMs: this.now(),
        ttlMs: grant.ttlMs,
      });
      return {
        certificate,
        network_public: this.networkId,
        admin_id: admin.nodeId,
        members: this.rows(),
        labels: grant.labels,
      };
    });
    admin.ops.set('network.members', () => ({ members: this.rows() }));
    admin.ops.set('network.revocations', () => ({
      revoked: [...this.revoked].sort(),
    }));
    admin.ops.set('network.renew', (_body, session) => {
      const held = session.certificate;
      if (held === null) {
        throw new PeerUnauthorizedError('hello is required');
      }
      this.renewals += 1;
      const certificate = issueCertificate({
        networkSecret: this.networkSecret,
        node: held.node,
        application: held.application,
        permissions: [...held.permissions],
        tenant: held.tenant,
        nowMs: this.now(),
        ttlMs: this.renewTtlMs,
      });
      session.certificate = parseCertificate(certificate);
      return { certificate };
    });
  }

  renewTtlMs = 60_000;
}
