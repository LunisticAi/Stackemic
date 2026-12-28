import { describe, expect, expectTypeOf, it } from 'vitest';

import { generateStackemicDeclarations } from '../../src/declarations.js';
import { generateClientModule } from '../../src/module.js';
import type { PeerChannel } from '../../src/peer/channel.js';
import {
  createPeerClient,
  type StackemicPeerClient,
} from '../../src/peer/facade.js';
import type { LightMember } from '../../src/peer/member.js';
import type { StackemicClientArtifacts } from '../../src/types.js';
import { makeStrictArtifact } from '../helpers/strict-fixture.js';

function artifacts() {
  const endpoint = (id: string, method: string, transport = 'json') => ({
    id,
    method,
    path: `/${id}`,
    summary: null,
    description: null,
    tags: [],
    path_params: [],
    query_params: [],
    request_required: false,
    request_schema: null,
    response_schema: null,
    response_transport: transport,
    stream_item_schema: transport === 'sse' ? { type: 'object' } : null,
    success_status: method === 'WEBSOCKET' ? null : '200',
    options: transport === 'sse' ? { stream: true } : {},
    error_contract: {},
    related_methods: [],
  });
  const method = (id: string, httpMethod: string) => ({
    endpoint_id: id,
    http_method: httpMethod,
    path: `/${id}`,
    path_params: [],
    query_params: [],
    has_body: false,
  });
  return makeStrictArtifact({
    endpoints: {
      'Echo.call': endpoint('Echo.call', 'POST'),
      'Echo.ticks': endpoint('Echo.ticks', 'GET', 'sse'),
      'Echo.socket': endpoint('Echo.socket', 'WEBSOCKET', 'websocket'),
      'Echo.local': endpoint('Echo.local', 'GET'),
    },
    stacks: {
      'demo:Echo': {
        export_name: 'Echo',
        model_name: 'Echo',
        module: 'demo',
        methods: {
          call: method('Echo.call', 'POST'),
          ticks: method('Echo.ticks', 'GET'),
          socket: method('Echo.socket', 'WEBSOCKET'),
          local: method('Echo.local', 'GET'),
        },
      },
    },
    exports: { Echo: 'demo:Echo' },
    models: { 'demo:Echo': { name: 'Echo', module: 'demo' } },
    peer_routes: {
      'route-call': { kind: 'call', endpoint_id: 'Echo.call' },
      'route-ticks': { kind: 'stream', endpoint_id: 'Echo.ticks' },
      'route-socket': { kind: 'websocket', endpoint_id: 'Echo.socket' },
    },
  } as never) as StackemicClientArtifacts;
}

describe('createPeerClient', () => {
  it('binds call routes to member.call and stream routes to member.openStream', async () => {
    const seen: unknown[][] = [];
    const channel = { fake: true };
    const member = {
      call: async (...args: unknown[]) => {
        seen.push(['call', ...args]);
        return { echoed: true };
      },
      openStream: async (...args: unknown[]) => {
        seen.push(['stream', ...args]);
        return channel;
      },
    } as unknown as LightMember;
    const client = createPeerClient(member, artifacts()) as unknown as Record<
      string,
      Record<string, (nodeId: string, input?: unknown) => Promise<unknown>>
    >;
    expect(Object.keys(client)).toEqual(['Echo']);
    expect(Object.keys(client.Echo).sort()).toEqual([
      'call',
      'socket',
      'ticks',
    ]);
    expect(await client.Echo.call('node', { a: 1 })).toEqual({ echoed: true });
    expect(await client.Echo.ticks('node', { n: 2 })).toBe(channel);
    expect(await client.Echo.socket('node')).toBe(channel);
    expect(seen).toEqual([
      ['call', 'node', 'route-call', { a: 1 }],
      ['stream', 'node', 'route-ticks', { n: 2 }],
      ['stream', 'node', 'route-socket', {}],
    ]);
  });

  it('gives an empty client when the artifacts expose nothing', () => {
    expect(createPeerClient({} as LightMember, makeStrictArtifact({}))).toEqual(
      {}
    );
  });

  it('types call results and channels', () => {
    type Artifacts = ReturnType<typeof artifacts>;
    type Bundle = {
      readonly stacks: Readonly<Record<string, unknown>>;
    };
    expectTypeOf<StackemicPeerClient<Artifacts, Bundle>>().toBeObject();
    expectTypeOf<PeerChannel>().toBeObject();
  });
});

describe('peer declarations', () => {
  it('emits StackemicPeerClient only when the artifacts expose routes', () => {
    const exposed = generateStackemicDeclarations(artifacts());
    expect(exposed).toContain(
      'export interface StackemicPeerClient extends __StackemicPeerClient<'
    );
    expect(exposed).toContain('from "@stackemic/typescript/peer"');
    expect(exposed).toContain(
      'export const stackemicArtifacts: StackemicGeneratedArtifacts'
    );
    const plain = generateStackemicDeclarations(makeStrictArtifact({}));
    expect(plain).not.toContain('StackemicPeerClient');
    expect(plain).not.toMatch(/\bstackemicArtifacts\b/);
  });
});

describe('peer module exports', () => {
  it('exports the artifacts for createPeerClient only when the artifacts expose routes', () => {
    const esm = generateClientModule(artifacts());
    expect(esm).toContain('export const stackemicArtifacts = __stackemicArtifacts');
    const cjs = generateClientModule(artifacts(), [], 'cjs');
    expect(cjs).toContain('exports.stackemicArtifacts = __stackemicArtifacts');
    const plain = generateClientModule(makeStrictArtifact({}));
    expect(plain).not.toMatch(/\bstackemicArtifacts\b/);
  });
});
