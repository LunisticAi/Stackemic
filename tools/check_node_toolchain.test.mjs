import assert from "node:assert/strict";
import test from "node:test";

import {
  npmVersionInvocation,
  readNpmVersion,
} from "./check_node_toolchain.mjs";

test("uses cmd.exe to execute the npm wrapper on Windows", () => {
  assert.deepEqual(
    npmVersionInvocation("win32", { ComSpec: "C:\\Windows\\System32\\cmd.exe" }),
    {
      command: "C:\\Windows\\System32\\cmd.exe",
      args: ["/d", "/s", "/c", "npm --version"],
    },
  );
});

test("falls back to cmd.exe when ComSpec is absent", () => {
  assert.equal(npmVersionInvocation("win32", {}).command, "cmd.exe");
});

test("executes npm directly on non-Windows platforms", () => {
  assert.deepEqual(npmVersionInvocation("linux", {}), {
    command: "npm",
    args: ["--version"],
  });
});

test("reads and trims npm version through selected invocation", () => {
  const calls = [];
  const version = readNpmVersion({
    platform: "win32",
    env: { ComSpec: "C:\\Windows\\System32\\cmd.exe" },
    execute(command, args, options) {
      calls.push({ command, args, options });
      return "11.6.2\r\n";
    },
  });

  assert.equal(version, "11.6.2");
  assert.deepEqual(calls, [{
    command: "C:\\Windows\\System32\\cmd.exe",
    args: ["/d", "/s", "/c", "npm --version"],
    options: { encoding: "utf8" },
  }]);
});
