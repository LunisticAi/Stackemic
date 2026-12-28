// Measure the relay path from a light member: the round trip of a call, the throughput of one
// stream, and the load of one code-server page through 1 to 20 streams. The host of the WebView
// proof bundles this page; the result leaves as one `PROOF` log line.
import * as iroh from 'iroh-wasm';
import {
  LightMember,
  MemoryMemberStore,
  decodeTicket,
  irohBrowserTransport,
  relaysOf,
} from 'peer-browser';

const CALLS = 200;
const PUMP_BYTES = 64 * 1024 * 1024;
const PUMP_RUNS = 3;
const STREAM_COUNTS = [1, 2, 4, 6, 10, 20];
const report = (step, detail = {}) =>
  console.log('PROOF ' + JSON.stringify({ step, ...detail }));
const round = (value) => Math.round(value * 10) / 10;
const sorted = (values) => [...values].sort((a, b) => a - b);
const at = (values, share) =>
  sorted(values)[Math.ceil(values.length * share) - 1];
const encoder = new TextEncoder();
const decoder = new TextDecoder();

async function calls(member, proof) {
  const times = [];
  for (let index = 0; index < CALLS; index += 1) {
    const started = performance.now();
    await member.call(proof.admin, proof.routes.call, { value: 'x' });
    times.push(performance.now() - started);
  }
  return { medianMs: round(at(times, 0.5)), p95Ms: round(at(times, 0.95)) };
}

/** The bytes of a stream until it closes with 1000. */
async function drain(stream, onBytes) {
  for await (const message of stream) {
    if (message.type === 'close') {
      if (message.code !== 1000)
        throw new Error(`the stream closed with ${message.code}`);
      return;
    }
    onBytes(message.data);
  }
  throw new Error('the stream ended without a close');
}

async function throughput(member, proof) {
  const rates = [];
  for (let run = 0; run < PUMP_RUNS; run += 1) {
    const stream = await member.openStream(proof.admin, proof.routes.pump);
    const started = performance.now();
    let received = 0;
    await stream.sendText(JSON.stringify({ bytes: PUMP_BYTES }));
    await drain(stream, (data) => (received += data.length));
    if (received !== PUMP_BYTES)
      throw new Error(`the pump sent ${received} bytes`);
    rates.push(received / 1024 / 1024 / ((performance.now() - started) / 1000));
    report('progress', { pump: run + 1 });
  }
  return { mibPerSecond: round(at(rates, 0.5)) };
}

async function request(member, proof, { path, size }) {
  const stream = await member.openStream(proof.admin, proof.routes.tunnel);
  const head = `GET ${path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n`;
  await stream.sendBytes(
    encoder.encode(`${head}Accept-Encoding: identity\r\n\r\n`)
  );
  let received = 0;
  let status = null;
  await drain(stream, (data) => {
    status ??= decoder.decode(data.subarray(0, 12));
    received += data.length;
  });
  if (!status?.endsWith('200') || received < size) {
    throw new Error(`${path} answered ${status} with ${received} bytes`);
  }
}

async function load(member, proof, streams) {
  const queue = [...proof.gets];
  const started = performance.now();
  const worker = async () => {
    for (let next = queue.shift(); next; next = queue.shift())
      await request(member, proof, next);
  };
  await Promise.all(Array.from({ length: streams }, worker));
  return round((performance.now() - started) / 1000);
}

async function run() {
  const proof = await (await fetch('./proof.json')).json();
  const relays = relaysOf(decodeTicket(proof.ticket), { allowInsecure: true });
  const member = await LightMember.join(proof.ticket, {
    transport: irohBrowserTransport({ relays, module: iroh }),
    store: new MemoryMemberStore(),
    application: 'peer-fixture',
    idleCheckMs: 0,
    helloTimeoutMs: 60_000,
    rpcTimeoutMs: 120_000,
  });
  try {
    const call = await calls(member, proof);
    report('progress', { call });
    const stream = await throughput(member, proof);
    const page = {};
    for (const streams of STREAM_COUNTS) {
      page[streams] = await load(member, proof, streams);
      report('progress', { streams, seconds: page[streams] });
    }
    report('bench', { call, stream, page, userAgent: navigator.userAgent });
  } finally {
    await member.close();
  }
}

run().catch((error) =>
  report('failed', { error: String(error?.stack ?? error).slice(0, 1500) })
);
