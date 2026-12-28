export type StackemicDocumentCommandId =
  | "stackemic.showRoutes"
  | "stackemic.showStackemicConfig"
  | "stackemic.explainEndpoint"
  | "stackemic.showMetadataSnapshot"
  | "stackemic.refreshMetadata";

export interface SourceLocation {
  uri: string;
  line: number;
  character: number;
}

export interface RouteResultItem {
  id: string;
  owner: string;
  methodName: string;
  path: string;
  httpMethod: string;
  policies: string[];
  health: string;
  source: SourceLocation;
}

export interface RoutesCommandResult {
  kind: "routes";
  title: string;
  routes: RouteResultItem[];
}

export interface JsonCommandResult {
  kind: "json";
  title: string;
  value: unknown;
}

export interface MarkdownCommandResult {
  kind: "markdown";
  title: string;
  markdown: string;
}

export interface RefreshCommandResult {
  kind: "refresh";
  message: string;
  documentCount: number;
}

export interface ErrorCommandResult {
  kind: "error";
  code: string;
  message: string;
}

export type SuccessfulCommandResult =
  | RoutesCommandResult
  | JsonCommandResult
  | MarkdownCommandResult
  | RefreshCommandResult;

export type StackemicCommandResult = SuccessfulCommandResult | ErrorCommandResult;

export interface ResultDocument {
  title: string;
  language: "json" | "markdown";
  contents: string;
}

interface CommandDefinition {
  id: StackemicDocumentCommandId;
  resultKind: SuccessfulCommandResult["kind"];
  requiresPosition: boolean;
}

export const DOCUMENT_COMMANDS: Readonly<Record<StackemicDocumentCommandId, CommandDefinition>> = {
  "stackemic.showRoutes": {
    id: "stackemic.showRoutes",
    resultKind: "routes",
    requiresPosition: false,
  },
  "stackemic.showStackemicConfig": {
    id: "stackemic.showStackemicConfig",
    resultKind: "json",
    requiresPosition: false,
  },
  "stackemic.explainEndpoint": {
    id: "stackemic.explainEndpoint",
    resultKind: "markdown",
    requiresPosition: true,
  },
  "stackemic.showMetadataSnapshot": {
    id: "stackemic.showMetadataSnapshot",
    resultKind: "json",
    requiresPosition: false,
  },
  "stackemic.refreshMetadata": {
    id: "stackemic.refreshMetadata",
    resultKind: "refresh",
    requiresPosition: false,
  },
};

export class StackemicCommandError extends Error {
  constructor(
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "StackemicCommandError";
  }
}

export interface ExecuteCommandClient {
  sendRequest(method: string, params: unknown): Promise<unknown>;
}

export async function executeTypedCommand(
  client: ExecuteCommandClient,
  command: StackemicDocumentCommandId,
  arguments_: readonly unknown[],
): Promise<SuccessfulCommandResult> {
  const response = await client.sendRequest("workspace/executeCommand", {
    command,
    arguments: [...arguments_],
  });
  return parseCommandResult(command, response);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function requiredString(value: unknown, field: string): string {
  if (typeof value !== "string" || value.length === 0) {
    throw new StackemicCommandError("INVALID_COMMAND_RESULT", `Language server returned invalid ${field}`);
  }
  return value;
}

function requiredNumber(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new StackemicCommandError("INVALID_COMMAND_RESULT", `Language server returned invalid ${field}`);
  }
  return value;
}

function parseSource(value: unknown): SourceLocation {
  if (!isRecord(value)) {
    throw new StackemicCommandError("INVALID_COMMAND_RESULT", "Language server returned invalid route source");
  }
  return {
    uri: requiredString(value.uri, "route source URI"),
    line: requiredNumber(value.line, "route source line"),
    character: requiredNumber(value.character, "route source character"),
  };
}

function parseRoute(value: unknown): RouteResultItem {
  if (!isRecord(value) || !Array.isArray(value.policies)) {
    throw new StackemicCommandError("INVALID_COMMAND_RESULT", "Language server returned invalid route data");
  }
  const policies = value.policies.map((policy) => requiredString(policy, "route policy"));
  return {
    id: requiredString(value.id, "route ID"),
    owner: requiredString(value.owner, "route owner"),
    methodName: requiredString(value.methodName, "route method name"),
    path: requiredString(value.path, "route path"),
    httpMethod: requiredString(value.httpMethod, "route HTTP method"),
    policies,
    health: requiredString(value.health, "route health"),
    source: parseSource(value.source),
  };
}

function parseError(value: Record<string, unknown>): ErrorCommandResult {
  return {
    kind: "error",
    code: requiredString(value.code, "error code"),
    message: requiredString(value.message, "error message"),
  };
}

export function parseCommandResult(
  command: StackemicDocumentCommandId,
  value: unknown,
): SuccessfulCommandResult {
  if (!isRecord(value) || typeof value.kind !== "string") {
    throw new StackemicCommandError(
      "INVALID_COMMAND_RESULT",
      "Language server returned an invalid command result",
    );
  }
  if (value.kind === "error") {
    const failure = parseError(value);
    throw new StackemicCommandError(failure.code, failure.message);
  }

  const expectedKind = DOCUMENT_COMMANDS[command].resultKind;
  if (value.kind !== expectedKind) {
    throw new StackemicCommandError(
      "INVALID_COMMAND_RESULT",
      `Language server returned ${value.kind}; ${command} requires ${expectedKind}`,
    );
  }

  if (value.kind === "routes") {
    if (!Array.isArray(value.routes)) {
      throw new StackemicCommandError("INVALID_COMMAND_RESULT", "Language server returned invalid routes");
    }
    return {
      kind: "routes",
      title: requiredString(value.title, "routes title"),
      routes: value.routes.map(parseRoute),
    };
  }
  if (value.kind === "json") {
    if (!("value" in value)) {
      throw new StackemicCommandError("INVALID_COMMAND_RESULT", "Language server returned JSON without a value");
    }
    return {
      kind: "json",
      title: requiredString(value.title, "JSON title"),
      value: value.value,
    };
  }
  if (value.kind === "markdown") {
    return {
      kind: "markdown",
      title: requiredString(value.title, "Markdown title"),
      markdown: requiredString(value.markdown, "Markdown content"),
    };
  }
  return {
    kind: "refresh",
    message: requiredString(value.message, "refresh message"),
    documentCount: requiredNumber(value.documentCount, "refresh document count"),
  };
}

export function resultDocument(result: JsonCommandResult | MarkdownCommandResult): ResultDocument {
  if (result.kind === "json") {
    return {
      title: result.title,
      language: "json",
      contents: `${JSON.stringify(result.value, null, 2) ?? "null"}\n`,
    };
  }
  return {
    title: result.title,
    language: "markdown",
    contents: `# ${result.title}\n\n${result.markdown.trim()}\n`,
  };
}

export class BoundedResultHistory<T> {
  private readonly entries = new Map<string, T>();

  constructor(private readonly limit: number) {
    if (!Number.isInteger(limit) || limit < 1) {
      throw new Error("Result history limit must be a positive integer");
    }
  }

  set(key: string, value: T): string | undefined {
    this.entries.delete(key);
    this.entries.set(key, value);
    if (this.entries.size <= this.limit) {
      return undefined;
    }
    const oldest = this.entries.keys().next().value as string;
    this.entries.delete(oldest);
    return oldest;
  }

  get(key: string): T | undefined {
    return this.entries.get(key);
  }

  delete(key: string): void {
    this.entries.delete(key);
  }

  clear(): void {
    this.entries.clear();
  }

  get size(): number {
    return this.entries.size;
  }
}
