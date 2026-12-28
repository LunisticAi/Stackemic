import Module from "node:module";
import path from "node:path";

/**
 * A stand-in for the `vscode` module, so the real `vscode-languageclient` code can
 * run under `node --test`. The command registry behaves like VS Code: registering
 * an ID that is already registered throws `command '<id>' already exists`.
 */
export interface FakeVscode {
  readonly commands: Map<string, (...args: unknown[]) => unknown>;
  registerCommand(id: string, handler?: (...args: unknown[]) => unknown): void;
}

const FAKE_MODULE_PATH = path.join(__dirname, "__fake_vscode__.js");

function inert(name: string): unknown {
  const target = function () {};
  return new Proxy(target, {
    get(_target, key) {
      if (key === "then") {
        return undefined;
      }
      if (key === "prototype") {
        return {};
      }
      if (key === Symbol.toPrimitive) {
        return () => name;
      }
      return inert(`${name}.${String(key)}`);
    },
    apply: () => inert(`${name}()`),
    construct: () => inert(`new ${name}`) as object,
  });
}

let installed: FakeVscode | undefined;

export function installFakeVscode(): FakeVscode {
  if (installed) {
    installed.commands.clear();
    return installed;
  }
  const commands = new Map<string, (...args: unknown[]) => unknown>();
  const registerCommand = (id: string, handler: (...args: unknown[]) => unknown = () => undefined) => {
    if (commands.has(id)) {
      throw new Error(`command '${id}' already exists`);
    }
    commands.set(id, handler);
    return { dispose: () => commands.delete(id) };
  };
  const vscode = new Proxy(
    {},
    {
      get(_target, key) {
        if (key === "__esModule") {
          return true;
        }
        if (key === "version") {
          return "1.116.0";
        }
        if (key === "commands") {
          return { registerCommand };
        }
        return inert(`vscode.${String(key)}`);
      },
    },
  );
  const moduleInternals = Module as unknown as {
    _resolveFilename: (request: string, ...rest: unknown[]) => string;
  };
  const resolve = moduleInternals._resolveFilename;
  moduleInternals._resolveFilename = function (request: string, ...rest: unknown[]) {
    return request === "vscode" ? FAKE_MODULE_PATH : resolve.call(this, request, ...rest);
  };
  const cache = Module.createRequire(__filename).cache;
  cache[FAKE_MODULE_PATH] = {
    id: FAKE_MODULE_PATH,
    filename: FAKE_MODULE_PATH,
    loaded: true,
    exports: vscode,
  } as unknown as NodeJS.Module;
  installed = {
    commands,
    registerCommand: (id, handler) => {
      registerCommand(id, handler);
    },
  };
  return installed;
}
