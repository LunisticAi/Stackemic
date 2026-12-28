import type { PeerAddress } from './transport.js';

/** A full member that this light member may dial. */
export interface MemberEntry {
  nodeId: string;
  address: PeerAddress;
  application: string;
  permissions: string[];
  state: string;
}

/** Everything that a light member keeps between runs. */
export interface MemberState {
  secretKey: Uint8Array;
  nodeId: string;
  networkId: string;
  adminId: string;
  adminAddress: PeerAddress;
  application: string;
  /** The certificate as the JSON that the admin issued. */
  certificate: string;
  members: MemberEntry[];
  revoked: string[];
  /** The display labels of the invite. */
  labels: string[];
}

export interface MemberStore {
  load(): Promise<MemberState | null>;
  save(state: MemberState): Promise<void>;
  clear(): Promise<void>;
}

function copy(state: MemberState): MemberState {
  return {
    ...structuredClone({ ...state, secretKey: undefined }),
    secretKey: state.secretKey.slice(),
  };
}

export class MemoryMemberStore implements MemberStore {
  private state: MemberState | null = null;

  async load(): Promise<MemberState | null> {
    return this.state === null ? null : copy(this.state);
  }

  async save(state: MemberState): Promise<void> {
    this.state = copy(state);
  }

  async clear(): Promise<void> {
    this.state = null;
  }
}

const STORE_NAME = 'state';
const KEY = 'member';

function settle<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

/**
 * The member state in IndexedDB. The browser keeps the raw secret key there: revoke a browser
 * member on logout, and give browser roles a short certificate lifetime.
 */
export class IndexedDbMemberStore implements MemberStore {
  constructor(private readonly name = 'stackemic-member') {}

  private open(): Promise<IDBDatabase> {
    const request = indexedDB.open(this.name, 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore(STORE_NAME);
    };
    return settle(request);
  }

  private async run<T>(
    mode: IDBTransactionMode,
    action: (store: IDBObjectStore) => IDBRequest<T>
  ): Promise<T> {
    const database = await this.open();
    try {
      const transaction = database.transaction(STORE_NAME, mode);
      const result = await settle(action(transaction.objectStore(STORE_NAME)));
      await new Promise<void>((resolve, reject) => {
        transaction.oncomplete = () => resolve();
        transaction.onerror = () => reject(transaction.error);
        transaction.onabort = () => reject(transaction.error);
        if (mode === 'readonly') {
          resolve();
        }
      });
      return result;
    } finally {
      database.close();
    }
  }

  async load(): Promise<MemberState | null> {
    const value = (await this.run('readonly', (store) => store.get(KEY))) as
      MemberState | undefined;
    return value === undefined ? null : copy(value);
  }

  async save(state: MemberState): Promise<void> {
    await this.run('readwrite', (store) => store.put(copy(state), KEY));
  }

  async clear(): Promise<void> {
    await this.run('readwrite', (store) => store.delete(KEY));
  }
}
