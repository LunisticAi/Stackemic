import assert from "node:assert/strict";
import test from "node:test";

import { WorkspaceTrustController } from "../src/workspaceTrust";

function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve = () => {};
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

test("untrusted activation does not start workspace execution", async () => {
  let listener = () => {};
  let starts = 0;
  let stops = 0;
  const controller = new WorkspaceTrustController(
    () => false,
    (registered) => {
      listener = registered;
      return { dispose() {} };
    },
    async () => {
      starts += 1;
    },
    async () => {
      stops += 1;
    },
    (error) => assert.fail(String(error)),
  );

  controller.activate();
  await Promise.resolve();
  assert.equal(starts, 0);

  listener();
  await Promise.resolve();
  assert.equal(starts, 1);

  await controller.deactivate();
  assert.equal(stops, 1);
});

test("shutdown before trust prevents later startup", async () => {
  let listener = () => {};
  let disposed = false;
  let starts = 0;
  const controller = new WorkspaceTrustController(
    () => false,
    (registered) => {
      listener = registered;
      return { dispose: () => (disposed = true) };
    },
    async () => {
      starts += 1;
    },
    async () => {},
    (error) => assert.fail(String(error)),
  );

  controller.activate();
  await controller.deactivate();
  listener();
  await Promise.resolve();

  assert.equal(disposed, true);
  assert.equal(starts, 0);
});

test("shutdown waits for trusted startup before stopping client", async () => {
  const startup = deferred();
  const calls: string[] = [];
  const controller = new WorkspaceTrustController(
    () => true,
    () => ({ dispose() {} }),
    async () => {
      calls.push("start");
      await startup.promise;
    },
    async () => {
      calls.push("stop");
    },
    (error) => assert.fail(String(error)),
  );

  controller.activate();
  const shutdown = controller.deactivate();
  assert.deepEqual(calls, ["start"]);
  startup.resolve();
  await shutdown;

  assert.deepEqual(calls, ["start", "stop"]);
});
