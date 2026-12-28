// Run a page of the WebView host on an Android emulator. As a command it runs the proof:
// node tests/peer/webview/android.mjs [--api 36]
// It needs JDK 21 (JAVA_HOME, else mise), the Android SDK (ANDROID_HOME), KVM, `npm run build`,
// `npm run build:wasm` and `iroh-relay` on PATH.
import { execFile, spawn } from 'node:child_process';
import { existsSync, mkdirSync, openSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs, promisify } from 'node:util';

import {
  RELAY_PORT,
  WORKSPACE_ROOT,
  startFixture,
  startRelay,
  stopAll,
} from '../harness.mjs';

const HOST = fileURLToPath(new URL('.', import.meta.url));
const APP = 'dev.stackemic.webviewproof';
const ANDROID_HOME =
  process.env.ANDROID_HOME || path.join(homedir(), '.local/share/android-sdk');
// A console port and an adb server of its own, so that other users of adb on this machine do not
// reach this emulator.
const PORT = 5680;
process.env.ANDROID_ADB_SERVER_PORT ??= '5039';
const SERIAL = `emulator-${PORT}`;
const BACKGROUND_MS = 300_000;
const SILENCE_MS = 420_000;
const exec = promisify(execFile);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const sdk = (file) => path.join(ANDROID_HOME, file);

async function environment() {
  const java =
    process.env.JAVA_HOME ||
    (
      await exec('mise', ['where', 'java@temurin-21.0.13.1+2.0.LTS'])
    ).stdout.trim();
  return { ...process.env, JAVA_HOME: java, ANDROID_HOME };
}

async function run(command, args, options = {}) {
  const { stdout } = await exec(command, args, {
    env: await environment(),
    maxBuffer: 64 * 1024 * 1024,
    ...options,
  });
  return stdout;
}

const adb = (...args) =>
  run(sdk('platform-tools/adb'), ['-s', SERIAL, ...args]);

/** Boot the emulator of one API level. `stop` ends the emulator that this call started. */
export async function bootEmulator(api) {
  const name = `stackemic-proof-${api}`;
  const avds = await run(sdk('emulator/emulator'), ['-list-avds']);
  if (!avds.split('\n').includes(name)) {
    await run(sdk('cmdline-tools/latest/bin/avdmanager'), [
      ...['create', 'avd', '-n', name, '-d', 'pixel_6'],
      ...['-k', `system-images;android-${api};google_apis;x86_64`],
    ]);
  }
  const devices = await run(sdk('platform-tools/adb'), ['devices']);
  if (devices.includes(SERIAL)) throw new Error(`${SERIAL} is already running`);
  const output = path.join(WORKSPACE_ROOT, '.test-data');
  mkdirSync(output, { recursive: true });
  const log = openSync(path.join(output, `${name}.log`), 'w');
  const child = spawn(
    sdk('emulator/emulator'),
    [
      ...[
        '-avd',
        name,
        '-port',
        String(PORT),
        '-no-window',
        '-no-audio',
        '-no-boot-anim',
      ],
      ...['-no-snapshot', '-gpu', 'swiftshader_indirect'],
    ],
    { env: await environment(), stdio: ['ignore', log, log], detached: true }
  );
  let stopping = false;
  child.once('exit', (code, signal) => {
    if (!stopping)
      console.log(
        `the emulator ended on its own: code ${code}, signal ${signal}`
      );
  });
  const stop = async () => {
    stopping = true;
    await adb('emu', 'kill').catch(() => undefined);
    await new Promise((resolve) => {
      if (child.exitCode !== null || child.signalCode !== null)
        return resolve();
      child.once('exit', resolve);
      setTimeout(() => {
        child.kill('SIGKILL');
        resolve();
      }, 60_000);
    });
  };
  try {
    const deadline = Date.now() + 900_000;
    for (;;) {
      if (child.exitCode !== null)
        throw new Error(`the emulator exited: see ${name}.log`);
      const booted = await adb('shell', 'getprop', 'sys.boot_completed').catch(
        () => ''
      );
      if (booted.trim() === '1') break;
      if (Date.now() > deadline) throw new Error('the emulator did not boot');
      await sleep(3_000);
    }
    const dump = await adb('shell', 'dumpsys', 'webviewupdate');
    const webview = /Current WebView package[^:]*:\s*\(([^,]+), ([^)]+)\)/.exec(
      dump
    )?.[2];
    return { webview: webview ?? 'unknown', stop };
  } catch (error) {
    await stop();
    throw error;
  }
}

/** Build the app with `proof` as its `proof.json`, install it, and start it. */
export async function startApp(proof, { page = 'proof' } = {}) {
  mkdirSync(path.join(HOST, 'public'), { recursive: true });
  writeFileSync(path.join(HOST, 'public/proof.json'), JSON.stringify(proof));
  const inHost = { cwd: HOST };
  if (!existsSync(path.join(HOST, 'node_modules')))
    await run('npm', ['ci'], inHost);
  await run('npx', ['vite', 'build'], {
    ...inHost,
    env: { ...(await environment()), STACKEMIC_PAGE: page },
  });
  if (!existsSync(path.join(HOST, 'android')))
    await run('npx', ['cap', 'add', 'android'], inHost);
  await run('npx', ['cap', 'sync', 'android'], inHost);
  await run('./gradlew', ['assembleDebug', '--quiet'], {
    cwd: path.join(HOST, 'android'),
  });
  await adb('reverse', `tcp:${RELAY_PORT}`, `tcp:${RELAY_PORT}`);
  await adb('uninstall', APP).catch(() => undefined);
  await adb(
    'install',
    path.join(HOST, 'android/app/build/outputs/apk/debug/app-debug.apk')
  );
  await adb('logcat', '-c');
}

/** Give each `PROOF` report of the page to `onStep` until it returns a value. */
export async function followSteps(onStep) {
  let logcat = null;
  let timer;
  let done = false;
  try {
    const result = new Promise((resolve, reject) => {
      const arm = () => {
        clearTimeout(timer);
        timer = setTimeout(
          () => reject(new Error('no step arrived in 420 s')),
          SILENCE_MS
        );
      };
      const seen = new Set();
      let queue = Promise.resolve();
      // A loaded host can drop the adb connection. A new logcat reads the buffer again, so
      // each report counts once.
      const listen = () => {
        if (done) return;
        logcat = spawn(
          sdk('platform-tools/adb'),
          ['-s', SERIAL, 'logcat', '-v', 'raw'],
          {
            stdio: ['ignore', 'pipe', 'inherit'],
          }
        );
        createInterface({ input: logcat.stdout }).on('line', (line) => {
          const at = line.indexOf('PROOF {');
          if (at < 0 || seen.has(line)) return;
          seen.add(line);
          const report = JSON.parse(line.slice(at + 'PROOF '.length));
          console.log(line.slice(at));
          queue = queue.then(async () => {
            const value = await onStep(report);
            if (value !== undefined) resolve(value);
            arm();
          });
          queue.catch(reject);
        });
        logcat.once('exit', (code) => {
          if (done) return;
          console.log(`logcat exited with ${code}: reconnecting`);
          const device = () =>
            run(sdk('platform-tools/adb'), ['-s', SERIAL, 'wait-for-device'], {
              timeout: 60_000,
            });
          setTimeout(() => device().then(listen, reject), 1_000);
        });
      };
      listen();
      arm();
    });
    await adb('shell', 'am', 'start', '-n', `${APP}/.MainActivity`);
    return await result;
  } finally {
    done = true;
    clearTimeout(timer);
    logcat?.kill();
  }
}

async function prove(api) {
  const summary = {
    api,
    webview: null,
    hiddenSeconds: null,
    cold: null,
    csp: [],
    passed: false,
  };
  let emulator = null;
  try {
    emulator = await bootEmulator(api);
    summary.webview = emulator.webview;
    await startRelay();
    const fixture = startFixture();
    if ((await fixture.read()).ready !== true)
      throw new Error('the fixture did not start');
    const invite = {
      op: 'invite',
      roles: ['phone'],
      labels: ['name.phone'],
      ttl_seconds: 3600,
    };
    const { ticket } = await fixture.send(invite);
    const routes = await fixture.send({ op: 'routes' });
    const admin = (await fixture.send({ op: 'address', node: 'admin' }))
      .node_id;
    await startApp({ ticket, routes, admin });
    let nodeId = null;
    summary.passed = await followSteps(async (report) => {
      if (report.step === 'csp')
        summary.csp.push([report.directive, report.blocked]);
      if (report.step === 'joined') nodeId = report.nodeId;
      if (report.step === 'streams') {
        const { sessions } = await fixture.send({
          op: 'light_sessions',
          node: 'admin',
        });
        const { members } = await fixture.send({ op: 'light_members' });
        for (const list of [sessions, members]) {
          const labels = list.find((item) => item.node_id === nodeId)?.labels;
          if (JSON.stringify(labels) !== '["name.phone"]') {
            throw new Error(
              `the labels of the phone are ${JSON.stringify(labels)}`
            );
          }
        }
      }
      if (report.step === 'background') {
        await adb('shell', 'input', 'keyevent', 'KEYCODE_HOME');
        await sleep(BACKGROUND_MS);
        await adb('shell', 'am', 'start', '-n', `${APP}/.MainActivity`);
      }
      if (report.step === 'resumed') {
        summary.hiddenSeconds = report.hiddenSeconds;
        summary.cold = report.cold;
      }
      if (report.step === 'held')
        await fixture.send({ op: 'revoke', node_id: nodeId });
      if (report.step === 'done') return true;
      if (report.step === 'failed') {
        summary.failed = { at: report.at, error: report.error };
        return false;
      }
      return undefined;
    });
  } catch (error) {
    summary.failed = { error: String(error?.message ?? error).slice(0, 2000) };
  } finally {
    await stopAll();
    await emulator?.stop();
  }
  console.log(JSON.stringify(summary));
  return summary.passed;
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { values } = parseArgs({
    options: { api: { type: 'string', default: '36' } },
  });
  process.exitCode = (await prove(Number(values.api))) ? 0 : 1;
}
