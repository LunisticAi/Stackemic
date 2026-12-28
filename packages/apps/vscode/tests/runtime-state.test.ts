import assert from "node:assert/strict";
import test from "node:test";
import {
  ObservedClientPhase,
  WorkspaceRuntimeAdapter,
  WorkspaceRuntimeController,
  WorkspaceRuntimeRegistry,
  WorkspaceRuntimeSnapshot,
} from "../src/runtimeState";

class FakeClient {
  readonly listeners = new Set<(phase: ObservedClientPhase) => void>();

  emit(phase: ObservedClientPhase): void {
    for (const listener of this.listeners) {
      listener(phase);
    }
  }
}

interface FakeRuntimeOptions {
  failStart?: string;
  failStop?: string;
}

function fakeAdapter(options: FakeRuntimeOptions = {}) {
  const clients: FakeClient[] = [];
  let starts = 0;
  let stops = 0;
  const adapter: WorkspaceRuntimeAdapter<FakeClient> = {
    create: () => {
      const client = new FakeClient();
      clients.push(client);
      return client;
    },
    start: async (client) => {
      starts += 1;
      client.emit("starting");
      if (options.failStart) {
        client.emit("failed");
        throw new Error(options.failStart);
      }
      client.emit("running");
    },
    stop: async (client) => {
      stops += 1;
      if (options.failStop) {
        throw new Error(options.failStop);
      }
      client.emit("stopped");
    },
    observe: (client, listener) => {
      client.listeners.add(listener);
      return { dispose: () => client.listeners.delete(listener) };
    },
  };
  return {
    adapter,
    clients,
    starts: () => starts,
    stops: () => stops,
  };
}

test("publishes explicit operation and language-client state transitions", async () => {
  const fake = fakeAdapter();
  const runtime = new WorkspaceRuntimeController(
    "file:///work/api",
    "api",
    fake.adapter,
  );
  const transitions: Array<[string, string, string]> = [];
  runtime.onDidChange((event) => {
    transitions.push([event.previous.phase, event.current.phase, event.source]);
  });

  const started = await runtime.start();

  assert.equal(started.phase, "running");
  assert.deepEqual(transitions, [
    ["stopped", "starting", "operation"],
    ["starting", "running", "client"],
  ]);
  assert.equal(runtime.activeClient, fake.clients[0]);

  const stopped = await runtime.stop();
  assert.equal(stopped.phase, "stopped");
  assert.deepEqual(transitions.slice(-2), [
    ["running", "stopping", "operation"],
    ["stopping", "stopped", "client"],
  ]);
  assert.equal(runtime.activeClient, undefined);
});

test("reports an unexpected client stop as a folder-local failure", async () => {
  const fake = fakeAdapter();
  const runtime = new WorkspaceRuntimeController(
    "file:///work/api",
    "api",
    fake.adapter,
  );
  await runtime.start();

  fake.clients[0].emit("stopped");

  assert.deepEqual(runtime.snapshot, {
    key: "file:///work/api",
    name: "api",
    phase: "failed",
    error: "Language client stopped unexpectedly",
    revision: 3,
  });
  assert.equal(runtime.activeClient, undefined);
});

test("starts workspace runtimes independently and retains each failure", async () => {
  const registry = new WorkspaceRuntimeRegistry<FakeClient>();
  const healthy = fakeAdapter();
  const broken = fakeAdapter({ failStart: "invalid Python" });
  registry.register("file:///work/healthy", "healthy", healthy.adapter);
  registry.register("file:///work/broken", "broken", broken.adapter);

  const result = await registry.startAll([
    "file:///work/healthy",
    "file:///work/broken",
  ]);

  assert.equal(result.running, 1);
  assert.deepEqual(
    result.failures.map(({ key, phase, error }) => ({ key, phase, error })),
    [{ key: "file:///work/broken", phase: "failed", error: "invalid Python" }],
  );
  assert.equal(registry.get("file:///work/healthy")?.snapshot.phase, "running");
  assert.equal(registry.get("file:///work/broken")?.snapshot.phase, "failed");
});

test("restarts only requested workspace runtime", async () => {
  const registry = new WorkspaceRuntimeRegistry<FakeClient>();
  const first = fakeAdapter();
  const second = fakeAdapter();
  const firstRuntime = registry.register(
    "file:///work/first",
    "first",
    first.adapter,
  );
  const secondRuntime = registry.register(
    "file:///work/second",
    "second",
    second.adapter,
  );
  await registry.startAll([firstRuntime.key, secondRuntime.key]);
  const secondBefore = secondRuntime.snapshot;

  await firstRuntime.restart();

  assert.equal(first.starts(), 2);
  assert.equal(first.stops(), 1);
  assert.equal(second.starts(), 1);
  assert.equal(second.stops(), 0);
  assert.equal(secondRuntime.snapshot, secondBefore);
});

test("serializes overlapping operations for one workspace", async () => {
  const fake = fakeAdapter();
  const runtime = new WorkspaceRuntimeController(
    "file:///work/api",
    "api",
    fake.adapter,
  );

  const [started, restarted] = await Promise.all([
    runtime.start(),
    runtime.restart(),
  ]);

  assert.equal(started.phase, "running");
  assert.equal(restarted.phase, "running");
  assert.equal(fake.starts(), 2);
  assert.equal(fake.stops(), 1);
});

test("registry relays folder-local events with immutable snapshots", async () => {
  const registry = new WorkspaceRuntimeRegistry<FakeClient>();
  const fake = fakeAdapter();
  const events: WorkspaceRuntimeSnapshot[] = [];
  registry.onDidChange((event) => events.push(event.current));
  const runtime = registry.register("file:///work/api", "api", fake.adapter);

  await runtime.start();

  assert.deepEqual(
    events.map(({ phase, revision }) => ({ phase, revision })),
    [
      { phase: "starting", revision: 1 },
      { phase: "running", revision: 2 },
    ],
  );
  assert.notEqual(events[0], events[1]);
});
