import { toBase64 } from './bytes.js';
import {
  parseCertificate,
  verifyCertificate,
  type Certificate,
} from './certificate.js';
import type { PeerChannel } from './channel.js';
import {
  CertificateExpiredError,
  CertificateSupersededError,
  PeerCallError,
  PeerRevokedError,
  PeerUnavailableError,
  ProtocolError,
} from './errors.js';
import { CLOSE_IDLE, CLOSE_NORMAL, CLOSE_REVOKED } from './framing.js';
import { newSecretKey, nodeIdOf } from './identity.js';
import {
  decodeAnswer,
  DEFAULT_MAX_MESSAGE_BYTES,
  encodeRequest,
  IDLE_SESSION_MS,
  JOIN_ALPN,
  JOIN_TIMEOUT_MS,
  RPC_TIMEOUT_MS,
} from './protocol.js';
import { openSession, type PeerSession } from './session.js';
import type { MemberEntry, MemberState, MemberStore } from './store.js';
import { decodeTicket } from './ticket.js';
import {
  addressFromWire,
  addressToWire,
  isNodeId,
  type PeerAddress,
  type PeerEndpoint,
  type PeerTransport,
} from './transport.js';
import { FrameReader, FRAME_BYTES } from './framing.js';

export interface LightMemberOptions {
  transport: PeerTransport;
  store: MemberStore;
  /** The clock in milliseconds. Tests set it; the default is `Date.now`. */
  now?: () => number;
  /** How often the idle check runs. 0 turns the timer off (call `sweepIdle` yourself). */
  idleCheckMs?: number;
  /**
   * How often the member asks the admin for revoked nodes while a session with another full member is
   * open: a revoked full member does not say it. The default is 60 s. The idle check runs it.
   */
  revocationCheckMs?: number;
  rpcTimeoutMs?: number;
  helloTimeoutMs?: number;
  maxBytes?: number;
  /**
   * The display labels that the hello sends. The default is the labels of the invite; an empty list
   * sends none.
   */
  labels?: string[];
}

export interface JoinOptions extends LightMemberOptions {
  /** The application name that the invite is for. */
  application: string;
}

export interface MemberEvents {
  /** A new session with a full member is open: the first one, or one after a lost connection. */
  connected: { nodeId: string };
  /** A connection to a full member ended. */
  closed: { nodeId: string; code: number; reason: string };
  /**
   * This light member is revoked: the full member `nodeId` closed with 4001 or refused the hello. It
   * fires once, and again only after a full member accepted this member in between.
   * It does not fire when this member drops a full member that the admin revoked.
   */
  revoked: { nodeId: string };
}

type Listener<K extends keyof MemberEvents> = (event: MemberEvents[K]) => void;

const IDLE_CHECK_MS = 10_000;
const REVOCATION_CHECK_MS = 60_000;

/**
 * A light member of a Stackemic node network. It holds no replicated data and serves nothing: it
 * calls exposed routes and opens route streams on full members.
 */
export class LightMember {
  private readonly sessions = new Map<string, PeerSession>();
  private readonly dialing = new Map<string, Promise<PeerSession>>();
  private readonly listeners = new Map<
    keyof MemberEvents,
    Set<(event: never) => void>
  >();
  private timer: ReturnType<typeof setInterval> | null = null;
  private renewing: Promise<Certificate> | null = null;
  private saving: Promise<void> = Promise.resolve();
  private selfRevoked = false;
  private revocationsReadAt = 0;
  private readonly now: () => number;
  private stopped = false;

  private constructor(
    private memberState: MemberState,
    private readonly endpoint: PeerEndpoint,
    private readonly options: LightMemberOptions
  ) {
    this.now = options.now ?? Date.now;
    const period = options.idleCheckMs ?? IDLE_CHECK_MS;
    if (period > 0) {
      this.timer = setInterval(() => void this.tick(), period);
      (this.timer as { unref?: () => void }).unref?.();
    }
  }

  /** Join the network of an invite ticket and keep the new state in the store. */
  static async join(
    ticketText: string,
    options: JoinOptions
  ): Promise<LightMember> {
    const ticket = decodeTicket(ticketText);
    const now = options.now ?? Date.now;
    const secretKey = newSecretKey();
    const nodeId = nodeIdOf(secretKey);
    const endpoint = await options.transport.bind({ secretKey, alpns: [] });
    try {
      const connection = await endpoint.connect(ticket.admin, JOIN_ALPN);
      let answer: Record<string, unknown>;
      try {
        const { id, data } = encodeRequest(
          'join.request',
          {
            secret: toBase64(ticket.secret),
            application: options.application,
            address: addressToWire(endpoint.address()),
            member: 'light',
          },
          { maxBytes: options.maxBytes }
        );
        const exchange = async () => {
          const stream = await connection.openStream();
          await stream.send(data);
          await stream.finish();
          const frame = await new FrameReader(stream).next(
            options.maxBytes ?? DEFAULT_MAX_MESSAGE_BYTES
          );
          if (frame === null || frame.kind !== FRAME_BYTES) {
            throw new ProtocolError('response is malformed');
          }
          return decodeAnswer(frame.payload, id);
        };
        answer = await withTimeout(
          exchange(),
          options.helloTimeoutMs ?? JOIN_TIMEOUT_MS,
          'the join took too long'
        );
      } finally {
        await connection
          .close(CLOSE_NORMAL, 'join done')
          .catch(() => undefined);
      }
      const certificate = parseCertificate(String(answer.certificate ?? ''));
      if (
        answer.network_public !== ticket.network ||
        certificate.node !== nodeId ||
        certificate.network !== ticket.network
      ) {
        throw new ProtocolError('join answer does not match the invite.');
      }
      if (
        answer.admin_id !== ticket.admin.nodeId ||
        !isNodeId(answer.admin_id)
      ) {
        throw new ProtocolError(
          'join answer names an admin other than the invite.'
        );
      }
      verifyCertificate(certificate, { network: ticket.network, nowMs: now() });
      const labels = answer.labels;
      if (
        !Array.isArray(labels) ||
        !labels.every((label): label is string => typeof label === 'string')
      ) {
        throw new ProtocolError('join answer is malformed');
      }
      const state: MemberState = {
        secretKey,
        nodeId,
        networkId: ticket.network,
        adminId: ticket.admin.nodeId,
        adminAddress: ticket.admin,
        application: options.application,
        certificate: String(answer.certificate),
        members: entriesOf(answer.members, nodeId),
        revoked: [],
        labels,
      };
      await options.store.save(state);
      return new LightMember(state, endpoint, options);
    } catch (error) {
      await endpoint.close().catch(() => undefined);
      throw error;
    }
  }

  /** Open the member that the store holds. It throws `CertificateExpiredError` when the certificate expired. */
  static async open(options: LightMemberOptions): Promise<LightMember> {
    const state = await options.store.load();
    if (state === null) {
      throw new PeerCallError(
        'not_joined',
        'this member has not joined a network: join with a ticket',
        400
      );
    }
    const certificate = parseCertificate(state.certificate);
    if (certificate.expiresAtMs <= (options.now ?? Date.now)()) {
      throw new CertificateExpiredError();
    }
    const endpoint = await options.transport.bind({
      secretKey: state.secretKey,
      alpns: [],
    });
    return new LightMember(state, endpoint, options);
  }

  get nodeId(): string {
    return this.memberState.nodeId;
  }

  get adminId(): string {
    return this.memberState.adminId;
  }

  get certificate(): Certificate {
    return parseCertificate(this.memberState.certificate);
  }

  /** A copy of the full members that this member may dial. */
  get members(): MemberEntry[] {
    return this.memberState.members.map((entry) => ({ ...entry }));
  }

  get revokedNodes(): string[] {
    return [...this.memberState.revoked];
  }

  /** True from the moment that a full member says that this member is revoked. */
  get isRevoked(): boolean {
    return this.selfRevoked;
  }

  /** The node IDs with an open session. */
  get openSessions(): string[] {
    return [...this.sessions]
      .filter(([, session]) => !session.isClosed)
      .map(([nodeId]) => nodeId);
  }

  on<K extends keyof MemberEvents>(
    event: K,
    listener: Listener<K>
  ): () => void {
    const set = this.listeners.get(event) ?? new Set();
    set.add(listener as (event: never) => void);
    this.listeners.set(event, set);
    return () => set.delete(listener as (event: never) => void);
  }

  private emit<K extends keyof MemberEvents>(
    event: K,
    payload: MemberEvents[K]
  ): void {
    for (const listener of this.listeners.get(event) ?? []) {
      try {
        (listener as Listener<K>)(payload);
      } catch {
        // A listener must not break the member.
      }
    }
  }

  private persist(): Promise<void> {
    const state = this.memberState;
    this.saving = this.saving.then(() => this.options.store.save(state));
    return this.saving;
  }

  private addressOf(nodeId: string): PeerAddress {
    if (nodeId === this.memberState.adminId) {
      return this.memberState.adminAddress;
    }
    const entry = this.memberState.members.find(
      (item) => item.nodeId === nodeId
    );
    if (entry === undefined) {
      throw new PeerUnavailableError(
        `unknown member ${nodeId}: refresh the members`
      );
    }
    return entry.address;
  }

  /** A session with a full member: the open one, or a new one dialed now. */
  async connect(nodeId: string): Promise<PeerSession> {
    if (this.stopped) {
      throw new PeerUnavailableError('this member is closed');
    }
    if (!isNodeId(nodeId)) {
      throw new ProtocolError('node ID must be 64 lowercase hex characters');
    }
    const open = this.sessions.get(nodeId);
    if (open !== undefined && !open.isClosed) {
      return open;
    }
    const pending = this.dialing.get(nodeId);
    if (pending !== undefined) {
      return pending;
    }
    const attempt = this.dial(nodeId).finally(() =>
      this.dialing.delete(nodeId)
    );
    this.dialing.set(nodeId, attempt);
    return attempt;
  }

  private async dial(nodeId: string): Promise<PeerSession> {
    const used = this.memberState.certificate;
    try {
      return await this.dialOnce(nodeId);
    } catch (error) {
      if (
        !(error instanceof CertificateSupersededError) ||
        nodeId === this.memberState.adminId
      ) {
        throw error;
      }
      await this.renewFrom(used);
      return this.dialOnce(nodeId);
    }
  }

  private async dialOnce(nodeId: string): Promise<PeerSession> {
    if (this.memberState.revoked.includes(nodeId)) {
      throw new PeerRevokedError('the peer is revoked');
    }
    const certificate = this.certificate;
    if (certificate.expiresAtMs <= this.now()) {
      throw new CertificateExpiredError();
    }
    const address = this.addressOf(nodeId);
    let session: PeerSession;
    try {
      session = await openSession(this.endpoint, address, this.memberState, {
        now: this.now,
        timeoutMs: this.options.helloTimeoutMs,
        rpcTimeoutMs: this.options.rpcTimeoutMs ?? RPC_TIMEOUT_MS,
        maxBytes: this.options.maxBytes,
        labels: this.options.labels ?? this.memberState.labels,
      });
    } catch (error) {
      if (error instanceof PeerRevokedError) {
        this.noteRevoked(nodeId);
      }
      throw error;
    }
    this.selfRevoked = false;
    this.sessions.set(nodeId, session);
    void session.closed.then((error) => this.onClosed(nodeId, session, error));
    this.emit('connected', { nodeId });
    if (nodeId === this.memberState.adminId) {
      try {
        await this.refreshRevocationsOn(session);
      } catch (error) {
        if (!(error instanceof CertificateSupersededError)) {
          throw error;
        }
        await this.renewOn(session);
      }
    }
    return session;
  }

  /** A full member says "revoked": it means this member, unless the admin revoked that member. */
  private noteRevoked(nodeId: string): void {
    if (this.selfRevoked || this.memberState.revoked.includes(nodeId)) {
      return;
    }
    this.selfRevoked = true;
    this.emit('revoked', { nodeId });
  }

  /**
   * Run a request on the session of a full member. After a role change the admin serves only the
   * renewal, and refuses a request before it runs: renew, and send the request once more. Another
   * full member closes the session instead. The request can have run then, so it is not repeated;
   * the next one opens a new session.
   */
  private async onSession<T>(
    nodeId: string,
    run: (session: PeerSession) => Promise<T>
  ): Promise<T> {
    const session = await this.connect(nodeId);
    const used = this.memberState.certificate;
    try {
      return await run(session);
    } catch (error) {
      if (
        !(error instanceof CertificateSupersededError) ||
        nodeId !== this.memberState.adminId ||
        session.isClosed
      ) {
        throw error;
      }
      await this.renewFrom(used);
      return run(await this.connect(nodeId));
    }
  }

  private onClosed(
    nodeId: string,
    session: PeerSession,
    error: PeerCallError
  ): void {
    if (this.sessions.get(nodeId) === session) {
      this.sessions.delete(nodeId);
    }
    this.emit('closed', {
      nodeId,
      ...(session.closeDetails ?? { code: 1006, reason: error.message }),
    });
    if (error instanceof PeerRevokedError) {
      this.noteRevoked(nodeId);
    }
  }

  /** Call an exposed route on a full member and return its data. */
  async call(
    nodeId: string,
    routeId: string,
    payload: Record<string, unknown> = {},
    headers?: Record<string, string>
  ): Promise<unknown> {
    const body: Record<string, unknown> = { route: routeId, payload };
    if (headers !== undefined && Object.keys(headers).length > 0) {
      body.headers = headers;
    }
    const answer = await this.onSession(nodeId, (session) =>
      session.request('network.call', body)
    );
    return answer.data;
  }

  /** Open a route stream or a WebSocket route on a full member. */
  async openStream(
    nodeId: string,
    routeId: string,
    payload: Record<string, unknown> = {}
  ): Promise<PeerChannel> {
    return this.onSession(nodeId, (session) =>
      session.openRouteStream(routeId, payload)
    );
  }

  /** Ask a full member (default: any open session, else the admin) for the live members. */
  async refreshMembers(nodeId?: string): Promise<MemberEntry[]> {
    const target = nodeId ?? this.openSessions[0] ?? this.memberState.adminId;
    const answer = await this.onSession(target, (session) =>
      session.request('network.members')
    );
    const revoked = new Set(this.memberState.revoked);
    this.memberState.members = entriesOf(
      answer.members,
      this.memberState.nodeId
    ).filter((entry) => !revoked.has(entry.nodeId));
    await this.persist();
    return this.members;
  }

  /** Ask the admin for the revoked nodes and close the sessions that it names. */
  async refreshRevocations(): Promise<string[]> {
    return this.onSession(this.memberState.adminId, (session) =>
      this.refreshRevocationsOn(session)
    );
  }

  private async refreshRevocationsOn(session: PeerSession): Promise<string[]> {
    const answer = await session.request('network.revocations');
    const revoked = Array.isArray(answer.revoked)
      ? answer.revoked.filter(isNodeId)
      : [];
    this.memberState.revoked = [...revoked].sort();
    this.revocationsReadAt = this.now();
    this.memberState.members = this.memberState.members.filter(
      (entry) => !revoked.includes(entry.nodeId)
    );
    await this.persist();
    for (const [nodeId, open] of [...this.sessions]) {
      if (revoked.includes(nodeId)) {
        await open.close(CLOSE_REVOKED, 'revoked').catch(() => undefined);
      }
    }
    return this.revokedNodes;
  }

  /**
   * Renew the certificate with the admin when less than a quarter of its lifetime is left. It
   * returns the new certificate, or `null` when the renewal is not due. A role change needs no
   * call: the member renews when a full member refuses its certificate as superseded.
   */
  async renewIfDue(): Promise<Certificate | null> {
    const certificate = this.certificate;
    const now = this.now();
    if (certificate.expiresAtMs <= now) {
      throw new CertificateExpiredError();
    }
    const lifetime = certificate.expiresAtMs - certificate.issuedAtMs;
    if (certificate.expiresAtMs - now >= lifetime / 4) {
      return null;
    }
    return this.renewFrom(this.memberState.certificate);
  }

  /** Replace the certificate `used`, unless another call or the dial replaced it already. */
  private async renewFrom(used: string): Promise<Certificate> {
    const session = await this.connect(this.memberState.adminId);
    return this.memberState.certificate === used
      ? this.renewOn(session)
      : this.certificate;
  }

  /** Renew on a session with the admin. Calls at the same time share one renewal. */
  private renewOn(session: PeerSession): Promise<Certificate> {
    this.renewing ??= this.requestRenewal(session).finally(() => {
      this.renewing = null;
    });
    return this.renewing;
  }

  private async requestRenewal(session: PeerSession): Promise<Certificate> {
    const answer = await session.request('network.renew');
    const text = String(answer.certificate ?? '');
    const renewed = parseCertificate(text);
    verifyCertificate(renewed, {
      network: this.memberState.networkId,
      nowMs: this.now(),
    });
    if (renewed.node !== this.memberState.nodeId) {
      throw new ProtocolError('renewed certificate belongs to another node');
    }
    this.memberState.certificate = text;
    await this.persist();
    await this.refreshRevocationsOn(session);
    return renewed;
  }

  /** Close the sessions that no stream holds and that nobody used for `IDLE_SESSION_MS`. */
  async sweepIdle(): Promise<string[]> {
    const closed: string[] = [];
    for (const [nodeId, session] of [...this.sessions]) {
      if (
        session.holds === 0 &&
        this.now() - session.lastUsedAt > IDLE_SESSION_MS
      ) {
        await session.close(CLOSE_IDLE, 'idle').catch(() => undefined);
        closed.push(nodeId);
      }
    }
    return closed;
  }

  private async tick(): Promise<void> {
    try {
      await this.sweepIdle();
      await this.renewIfDue();
      await this.checkRevocations();
    } catch {
      // The next tick tries again; a failed renewal shows when a connect needs the certificate.
    }
  }

  private async checkRevocations(): Promise<void> {
    const period = this.options.revocationCheckMs ?? REVOCATION_CHECK_MS;
    const others = this.openSessions.some(
      (nodeId) => nodeId !== this.memberState.adminId
    );
    if (others && this.now() - this.revocationsReadAt >= period) {
      await this.refreshRevocations();
    }
  }

  /** Close every session and the endpoint. The store keeps the state. */
  async close(): Promise<void> {
    this.stopped = true;
    if (this.timer !== null) {
      clearInterval(this.timer);
      this.timer = null;
    }
    for (const session of [...this.sessions.values()]) {
      await session.close(CLOSE_NORMAL, 'ended').catch(() => undefined);
    }
    this.sessions.clear();
    await this.saving.catch(() => undefined);
    await this.endpoint.close().catch(() => undefined);
  }

  /** Close the member and clear the store. A browser member calls this on logout. */
  async forget(): Promise<void> {
    await this.close();
    await this.options.store.clear();
  }
}

function entriesOf(value: unknown, selfId: string): MemberEntry[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const entries: MemberEntry[] = [];
  for (const row of value as Record<string, unknown>[]) {
    try {
      const address = addressFromWire(row.address);
      if (
        !isNodeId(row.node_id) ||
        row.node_id === selfId ||
        address.nodeId !== row.node_id
      ) {
        continue;
      }
      entries.push({
        nodeId: row.node_id,
        address,
        application: typeof row.application === 'string' ? row.application : '',
        permissions: Array.isArray(row.permissions)
          ? row.permissions.map(String)
          : [],
        state: typeof row.state === 'string' ? row.state : 'unknown',
      });
    } catch {
      // A malformed row is not a member that this client can dial.
    }
  }
  return entries;
}

function withTimeout<T>(
  promise: Promise<T>,
  ms: number,
  message: string
): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => reject(new PeerUnavailableError(message)), ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}
