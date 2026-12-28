import { execFile } from "node:child_process";

/** First-run setup can create the environment and install the bundled wheels. */
const PREPARE_TIMEOUT_MS = 300_000;

/** A server environment setup failure; retrying the same setup fails the same way. */
export class ServerSetupError extends Error {
  override name = "ServerSetupError";
}

/**
 * Runs the launcher in `--prepare` mode and returns the server Python it reports.
 * The language client starts only after this resolves, so a setup failure is
 * reported once instead of making the client restart a server that cannot start.
 */
export function prepareServerEnvironment(
  command: string,
  args: string[],
  options: { cwd?: string; timeoutMs?: number } = {},
): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(
      command,
      args,
      {
        cwd: options.cwd,
        encoding: "utf-8",
        maxBuffer: 16 * 1024 * 1024,
        timeout: options.timeoutMs ?? PREPARE_TIMEOUT_MS,
      },
      (error, stdout, stderr) => {
        if (error) {
          const reason = stderr.trim() || error.message;
          reject(new ServerSetupError(reason));
          return;
        }
        let python: unknown;
        try {
          python = (JSON.parse(stdout) as { python?: unknown }).python;
        } catch {
          python = undefined;
        }
        if (typeof python !== "string" || !python) {
          reject(
            new ServerSetupError(
              `Stackemic server setup did not report the server Python: ${stdout.trim()}`,
            ),
          );
          return;
        }
        resolve(python);
      },
    );
  });
}
