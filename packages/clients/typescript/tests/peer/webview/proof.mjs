// The WebView proof: one light member joins, streams, waits in the background, renews, and is
// revoked. Each step leaves as one log line, the only channel to the driver.
import * as iroh from 'iroh-wasm';
import {
  IndexedDbMemberStore,
  LightMember,
  decodeTicket,
  irohBrowserTransport,
  relaysOf,
} from 'peer-browser';

const PHASE = 'proof-phase';
const HIDDEN_AT = 'proof-hidden-at';
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const report = (step, detail = {}) =>
  console.log('PROOF ' + JSON.stringify({ step, ...detail }));
const check = (value, message) => {
  if (!value) throw new Error(message);
};
const decoder = new TextDecoder();

let current = 'environment';
let proof;
let relays;
const revocations = [];

const options = () => ({
  transport: irohBrowserTransport({ relays, module: iroh }),
  store: new IndexedDbMemberStore('stackemic-webview-proof'),
  idleCheckMs: 0,
  helloTimeoutMs: 60_000,
  rpcTimeoutMs: 60_000,
});

/** Member B is dialable through the relay once the admin lists its relay URL. */
async function memberB(member) {
  const deadline = Date.now() + 60_000;
  for (;;) {
    const entry = (await member.refreshMembers()).find(
      (item) => item.nodeId !== proof.admin && item.address.relayUrl
    );
    if (entry) return entry.nodeId;
    if (Date.now() > deadline) throw new Error('member B has no relay address');
    await sleep(250);
  }
}

async function echo(member) {
  const socket = await member.openStream(
    await memberB(member),
    proof.routes.socket
  );
  await socket.sendText('hello');
  const answer = await socket.receive();
  await socket.close(1000, 'done');
  check(answer.data === 'echo:hello', 'the socket route did not answer');
}

async function join() {
  current = 'joined';
  await options().store.clear();
  const member = await LightMember.join(proof.ticket, {
    ...options(),
    application: 'peer-fixture',
  });
  const wasm = performance
    .getEntriesByType('resource')
    .map((entry) => entry.name)
    .find((name) => name.endsWith('.wasm'));
  check(
    wasm?.startsWith(location.origin),
    'the module did not come from the app bundle'
  );
  report('joined', { nodeId: member.nodeId, wasm });
  return member;
}

async function streams(member) {
  current = 'streams';
  const answer = await member.call(proof.admin, proof.routes.call, {
    value: 'x',
  });
  check(answer.value === 'x', 'the call did not answer');
  let text = '';
  let code = null;
  for await (const message of await member.openStream(
    proof.admin,
    proof.routes.bytes
  )) {
    if (message.type === 'close') code = message.code;
    else
      text +=
        message.type === 'text' ? message.data : decoder.decode(message.data);
  }
  check(
    code === 1000 && text.includes('"n": 2'),
    `the byte stream ended with ${code}`
  );
  await echo(member);
  report('streams');
}

/** Wait until the app left the screen and came back. */
function returned() {
  return new Promise((resolve) => {
    let hidden = false;
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') {
        hidden = true;
        localStorage.setItem(HIDDEN_AT, String(Date.now()));
      } else if (hidden) resolve();
    });
  });
}

async function background() {
  current = 'background';
  await sleep(20_000);
  const back = returned();
  localStorage.setItem(PHASE, 'background');
  report('background');
  await back;
}

async function resumed(old, cold) {
  current = 'resumed';
  const hiddenSeconds = Math.round(
    (Date.now() - Number(localStorage.getItem(HIDDEN_AT))) / 1000
  );
  localStorage.removeItem(PHASE);
  await old?.close();
  const member = await LightMember.open(options());
  member.on('revoked', (event) => revocations.push(event));
  const before = member.certificate.expiresAtMs;
  const renewed = await member.renewIfDue();
  check(
    renewed !== null && renewed.expiresAtMs > before,
    'the certificate was not renewed'
  );
  await echo(member);
  report('resumed', { cold, hiddenSeconds });
  return member;
}

async function held(member) {
  current = 'held';
  const stream = await member.openStream(proof.admin, proof.routes.hold);
  await stream.receive();
  report('held');
  for (;;) {
    const message = await stream.receive();
    if (message.type === 'close') return message.code;
  }
}

async function revoked(member, code) {
  current = 'revoked';
  check(code === 4001, `the stream closed with ${code}`);
  const deadline = Date.now() + 10_000;
  while (revocations.length === 0 && Date.now() < deadline) await sleep(100);
  check(revocations.length > 0, 'no revoked event came');
  await member.close();
  let refused = null;
  try {
    const again = await LightMember.open(options());
    await again.call(proof.admin, proof.routes.call, { value: 'x' });
    await again.close();
  } catch (error) {
    refused = error.code ?? error.message;
  }
  check(refused !== null, 'a revoked member could still call');
  report('revoked', { refused });
}

async function run() {
  report('environment', {
    userAgent: navigator.userAgent,
    origin: location.origin,
  });
  proof = await (await fetch('./proof.json')).json();
  relays = relaysOf(decodeTicket(proof.ticket), { allowInsecure: true });
  // A new page load in the background phase means that the system ended the process.
  const cold = localStorage.getItem(PHASE) === 'background';
  let member = null;
  if (!cold) {
    member = await join();
    await streams(member);
    await background();
  }
  member = await resumed(member, cold);
  await revoked(member, await held(member));
  report('done');
}

run().catch((error) => {
  report('failed', {
    at: current,
    error: String(error?.message ?? error).slice(0, 300),
    stack: String(error?.stack ?? '').slice(0, 1200),
  });
});
