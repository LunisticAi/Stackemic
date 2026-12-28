// A browser light member: it joins through the relay, reads a byte stream on the admin and a
// WebSocket route on member B, and on a second load reopens itself from IndexedDB.
import {
  IndexedDbMemberStore,
  LightMember,
  decodeTicket,
  irohBrowserTransport,
  newSecretKey,
  relaysOf,
} from '/dist/peer-browser.js';
import * as iroh from '/wasm/iroh_wasm.js';

const params = new URLSearchParams(location.search);
const ticket = decodeTicket(params.get('ticket'));
// The relay comes from the ticket. The local dev relay is http, so the test allows it.
const relays = relaysOf(ticket, { allowInsecure: true });
let strictRefusal = null;
try {
  relaysOf(ticket);
} catch (error) {
  strictRefusal = String(error?.message ?? error);
}
const routes = JSON.parse(params.get('routes'));
const admin = params.get('admin');
const decoder = new TextDecoder();

const options = () => ({
  transport: irohBrowserTransport({ relays, module: iroh }),
  store: new IndexedDbMemberStore('stackemic-peer-e2e'),
  idleCheckMs: 0,
  helloTimeoutMs: 30_000,
  rpcTimeoutMs: 30_000,
});

/** Member B is dialable through the relay once the admin lists its relay URL. */
async function memberB(member) {
  const deadline = Date.now() + 60_000;
  for (;;) {
    const entry = (await member.refreshMembers()).find(
      (item) => item.nodeId !== admin && item.address.relayUrl
    );
    if (entry) return entry.nodeId;
    if (Date.now() > deadline) throw new Error('member B has no relay address');
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

async function first() {
  const store = new IndexedDbMemberStore('stackemic-peer-e2e');
  await store.clear();
  console.log('joining');
  const member = await LightMember.join(params.get('ticket'), {
    ...options(),
    application: 'peer-fixture',
  });
  try {
    console.log('joined', member.nodeId);
    const chunks = [];
    let closeCode = null;
    const stream = await member.openStream(admin, routes.bytes);
    for await (const message of stream) {
      if (message.type === 'close') closeCode = message.code;
      else
        chunks.push(
          message.type === 'text' ? message.data : decoder.decode(message.data)
        );
    }
    console.log('bytes read', closeCode);
    const other = await memberB(member);
    const socket = await member.openStream(other, routes.socket);
    await socket.sendText('hello');
    const echo = await socket.receive();
    await socket.close(1000, 'done');
    return { nodeId: member.nodeId, chunks, closeCode, echo, other, relays, strictRefusal };
  } finally {
    await member.close();
  }
}

async function reopen() {
  const member = await LightMember.open(options());
  try {
    const answer = await member.call(admin, routes.call, { value: 'again' });
    return { nodeId: member.nodeId, answer };
  } finally {
    await member.close();
  }
}

/** No relay answers: the endpoint still starts, and a dial through the relay fails. */
async function unreachable() {
  const started = performance.now();
  const endpoint = await irohBrowserTransport({
    relays: ['https://relay.invalid'],
    module: iroh,
  }).bind({ secretKey: newSecretKey(), alpns: [] });
  const boundMs = performance.now() - started;
  const { relayUrl } = endpoint.address();
  const dialError = await endpoint
    .connect(
      { nodeId: admin, relayUrl: 'https://relay.invalid', directAddresses: [] },
      new Uint8Array([1])
    )
    .then(
      () => null,
      (error) => error.name
    );
  await endpoint.close();
  return { boundMs, relayUrl, dialError };
}

const runs = { first, reopen, unreachable };
runs[params.get('run') ?? 'first']().then(
  (result) => {
    window.__peerResult = { ok: true, ...result };
  },
  (error) => {
    window.__peerResult = { ok: false, error: String(error?.stack ?? error) };
  }
);
