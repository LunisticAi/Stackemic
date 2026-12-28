/** An error that a peer answered, or that the peer protocol raises locally. Each class has one stable code. */
export class PeerCallError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status = 500) {
    super(message);
    this.name = new.target.name;
    this.code = code;
    this.status = status;
  }
}

/** The network admin revoked this node, or the peer is revoked. */
export class PeerRevokedError extends PeerCallError {
  constructor(message = 'peer is revoked', status = 403) {
    super('peer_revoked', message, status);
  }
}

/** The admin changed the roles of the node: renew the certificate. */
export class CertificateSupersededError extends PeerCallError {
  constructor(
    message = 'certificate is superseded: renew it with the admin',
    status = 403
  ) {
    super('certificate_superseded', message, status);
  }
}

/** The certificate expired. Join again with a new ticket. Raised locally only. */
export class CertificateExpiredError extends PeerCallError {
  constructor(
    message = 'certificate has expired: join again with a new ticket',
    status = 403
  ) {
    super('certificate_expired', message, status);
  }
}

/** A certificate or a membership claim is not valid. */
export class MembershipError extends PeerCallError {
  constructor(message = 'membership is invalid', status = 403) {
    super('membership_invalid', message, status);
  }
}

export class PeerUnauthorizedError extends PeerCallError {
  constructor(message = 'peer is unauthorized', status = 403) {
    super('peer_unauthorized', message, status);
  }
}

export class PeerUnavailableError extends PeerCallError {
  constructor(message = 'peer is unavailable', status = 503) {
    super('peer_unavailable', message, status);
  }
}

/** The light session has too many open streams: retry after one of them closes. */
export class PeerStreamLimitError extends PeerCallError {
  readonly retryable = true;

  constructor(message = 'too many open streams', status = 429) {
    super('stream_limit', message, status);
  }
}

/** A peer stream ended with a close code: a close frame, a reset, or a stop. */
export class PeerStreamClosedError extends PeerCallError {
  readonly closeCode: number;
  readonly reason: string;

  constructor(closeCode: number, reason = '') {
    super(
      'peer_stream_closed',
      `peer stream closed (${closeCode}): ${reason}`,
      503
    );
    this.closeCode = closeCode;
    this.reason = reason;
  }
}

export class ProtocolError extends PeerCallError {
  constructor(message = 'protocol error', status = 400) {
    super('protocol_invalid', message, status);
  }
}

/** The error that a closed connection means: the close code names a revocation, a cut-off or an expiry. */
export function errorForClose(code: number, reason: string): PeerCallError {
  switch (code) {
    case 4001:
      return new PeerRevokedError('peer closed the connection: revoked');
    case 4002:
      return new CertificateSupersededError(
        'peer closed the connection: certificate superseded'
      );
    case 4003:
      return new CertificateExpiredError(
        'peer closed the connection: certificate expired'
      );
    default:
      return new PeerUnavailableError(
        `connection closed (${code} ${reason})`.trimEnd()
      );
  }
}

/** The error class of a code that a peer answered. An unknown code gives a plain `PeerCallError`. */
export function errorForCode(
  code: string,
  message: string,
  status: number
): PeerCallError {
  switch (code) {
    case 'peer_revoked':
      return new PeerRevokedError(message, status);
    case 'certificate_superseded':
      return new CertificateSupersededError(message, status);
    case 'certificate_expired':
      return new CertificateExpiredError(message, status);
    case 'membership_invalid':
      return new MembershipError(message, status);
    case 'peer_unauthorized':
      return new PeerUnauthorizedError(message, status);
    case 'peer_unavailable':
      return new PeerUnavailableError(message, status);
    case 'protocol_invalid':
      return new ProtocolError(message, status);
    case 'stream_limit':
      return new PeerStreamLimitError(message, status);
    default:
      return new PeerCallError(code, message, status);
  }
}
