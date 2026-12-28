import 'fake-indexeddb/auto';

import { describe, expect, it } from 'vitest';

import {
  IndexedDbMemberStore,
  MemoryMemberStore,
  type MemberState,
  type MemberStore,
} from '../../src/peer/store.js';

const node = (digit: string) => digit.repeat(64);

function sample(): MemberState {
  return {
    secretKey: new Uint8Array(32).fill(7),
    nodeId: node('a'),
    networkId: node('b'),
    adminId: node('c'),
    adminAddress: {
      nodeId: node('c'),
      relayUrl: 'https://relay.example.test',
      directAddresses: ['192.0.2.1:4000'],
    },
    application: 'app',
    certificate: '{"body":{},"signature":""}',
    labels: ['name.phone'],
    members: [
      {
        nodeId: node('d'),
        address: { nodeId: node('d'), relayUrl: null, directAddresses: [] },
        application: 'app',
        permissions: ['client'],
        state: 'connected',
      },
    ],
    revoked: [node('e')],
  };
}

const stores: [string, () => MemberStore][] = [
  ['memory', () => new MemoryMemberStore()],
  ['indexeddb', () => new IndexedDbMemberStore(`test-${Math.random()}`)],
];

describe.each(stores)('%s member store', (_name, make) => {
  it('loads null before a save', async () => {
    expect(await make().load()).toBeNull();
  });

  it('saves, loads and clears the state', async () => {
    const store = make();
    await store.save(sample());
    const loaded = await store.load();
    expect(loaded).toEqual(sample());
    expect(loaded?.secretKey).toBeInstanceOf(Uint8Array);
    await store.clear();
    expect(await store.load()).toBeNull();
  });

  it('replaces the state on a second save and hands out copies', async () => {
    const store = make();
    await store.save(sample());
    const changed = sample();
    changed.revoked = [];
    await store.save(changed);
    const loaded = (await store.load()) as MemberState;
    expect(loaded.revoked).toEqual([]);
    loaded.secretKey.fill(0);
    expect(((await store.load()) as MemberState).secretKey[0]).toBe(7);
  });
});

describe('indexeddb member store', () => {
  it('keeps the state for a new store object with the same name', async () => {
    await new IndexedDbMemberStore('shared-name').save(sample());
    expect(await new IndexedDbMemberStore('shared-name').load()).toEqual(
      sample()
    );
  });
});
