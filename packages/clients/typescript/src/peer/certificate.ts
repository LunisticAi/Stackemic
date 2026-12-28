import { ed25519 } from '@noble/curves/ed25519.js';

import { fromBase64, fromHex } from './bytes.js';
import { canonicalJson } from './canonical.js';
import {
  CertificateExpiredError,
  MembershipError,
  PeerRevokedError,
  ProtocolError,
} from './errors.js';

export const CERTIFICATE_VERSION = 4;
export const MAX_CLOCK_DRIFT_MS = 300_000;

/** A version 4 certificate: integer millisecond timestamps and ASCII-only text. */
export interface Certificate {
  readonly network: string;
  readonly node: string;
  readonly application: string;
  readonly permissions: readonly string[];
  readonly tenant: string | null;
  readonly issuedAtMs: number;
  readonly expiresAtMs: number;
  readonly serial: string;
  readonly signature: Uint8Array;
}

function malformed(): ProtocolError {
  return new ProtocolError('certificate is malformed');
}

function ascii(value: unknown): string {
  if (typeof value !== 'string') {
    throw malformed();
  }
  for (let index = 0; index < value.length; index += 1) {
    if (value.charCodeAt(index) > 0x7f) {
      throw malformed();
    }
  }
  return value;
}

function milliseconds(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) {
    throw malformed();
  }
  return value;
}

export function parseCertificate(json: string): Certificate {
  try {
    const outer = JSON.parse(json) as {
      body?: Record<string, unknown>;
      signature?: unknown;
    };
    const body = outer.body;
    if (
      typeof body !== 'object' ||
      body === null ||
      typeof outer.signature !== 'string'
    ) {
      throw malformed();
    }
    if (body.v !== CERTIFICATE_VERSION) {
      throw new ProtocolError(
        `certificate version ${String(body.v)} is not supported: this release reads version ${CERTIFICATE_VERSION}. Create the network again and join each node again.`
      );
    }
    if (!Array.isArray(body.permissions)) {
      throw malformed();
    }
    return {
      network: ascii(body.network),
      node: ascii(body.node),
      application: ascii(body.application),
      permissions: body.permissions.map(ascii),
      tenant: body.tenant === null ? null : ascii(body.tenant),
      issuedAtMs: milliseconds(body.issued_at_ms),
      expiresAtMs: milliseconds(body.expires_at_ms),
      serial: ascii(body.serial),
      signature: fromBase64(outer.signature),
    };
  } catch (error) {
    if (error instanceof ProtocolError) {
      throw error;
    }
    throw malformed();
  }
}

/** The body that the network key signed. */
export function certificateBody(
  certificate: Certificate
): Record<string, unknown> {
  return {
    v: CERTIFICATE_VERSION,
    network: certificate.network,
    node: certificate.node,
    application: certificate.application,
    permissions: [...certificate.permissions],
    tenant: certificate.tenant,
    issued_at_ms: certificate.issuedAtMs,
    expires_at_ms: certificate.expiresAtMs,
    serial: certificate.serial,
  };
}

/** The bytes that the network key signed (the canonical JSON of the body). */
export function signedBytes(certificate: Certificate): Uint8Array {
  return canonicalJson(certificateBody(certificate));
}

/** The certificate as the JSON that Python reads and that the store keeps. */
export function certificateToJson(certificate: Certificate): string {
  let binary = '';
  for (const byte of certificate.signature) {
    binary += String.fromCharCode(byte);
  }
  return JSON.stringify({
    body: certificateBody(certificate),
    signature: btoa(binary),
  });
}

export interface VerifyOptions {
  network: string;
  nowMs: number;
  maxClockDriftMs?: number;
  revoked?: Iterable<string>;
}

/** Check a certificate like Python `verify_certificate`; the light member holds no cut-offs. */
export function verifyCertificate(
  certificate: Certificate,
  options: VerifyOptions
): void {
  if (certificate.network !== options.network) {
    throw new MembershipError('certificate belongs to another network');
  }
  let valid = false;
  try {
    valid = ed25519.verify(
      certificate.signature,
      signedBytes(certificate),
      fromHex(certificate.network)
    );
  } catch {
    valid = false;
  }
  if (!valid) {
    throw new MembershipError('signature is invalid');
  }
  if (certificate.expiresAtMs <= options.nowMs) {
    throw new CertificateExpiredError('certificate has expired');
  }
  if (
    certificate.issuedAtMs >
    options.nowMs + (options.maxClockDriftMs ?? MAX_CLOCK_DRIFT_MS)
  ) {
    throw new MembershipError('certificate is issued in the future');
  }
  for (const node of options.revoked ?? []) {
    if (node === certificate.node) {
      throw new PeerRevokedError('certificate is revoked');
    }
  }
}
