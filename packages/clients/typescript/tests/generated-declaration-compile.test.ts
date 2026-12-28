import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

import { describe, expect, it } from 'vitest';
import ts from 'typescript';
import { StackemicTanstack } from '@lunisticai/stackemic-tanstack';

import { generateStackemicDeclarations } from '../src/declarations.js';
import { makeStrictArtifact } from './helpers/strict-fixture.js';

const PACKAGE_ROOT = path.resolve(__dirname, '..');

function referencedArtifact() {
  const modelId = 'demo.models:Widget';
  return makeStrictArtifact({
    schemas: {
      WidgetResult: {
        type: 'object',
        properties: {
          id: { type: 'integer' },
          screens: {
            type: 'array',
            items: {
              type: 'object',
              properties: {
                name: { type: 'string' },
                title: { type: 'string' },
              },
              required: ['name', 'title'],
              additionalProperties: false,
            },
          },
          label: {
            anyOf: [{ type: 'string' }, { type: 'null' }],
          },
        },
        required: ['id', 'screens', 'label'],
        additionalProperties: false,
      },
    },
    endpoints: {
      'Widget.get': {
        id: 'Widget.get',
        method: 'GET',
        path: '/widgets/{id}',
        summary: null,
        description: null,
        tags: [],
        path_params: ['id'],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: { $ref: '#/components/schemas/WidgetResult' },
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Widget.maybe': {
        id: 'Widget.maybe',
        method: 'GET',
        path: '/widgets/maybe',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: {
          anyOf: [
            { $ref: '#/components/schemas/WidgetResult' },
            { type: 'null' },
          ],
        },
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Widget.list': {
        id: 'Widget.list',
        method: 'GET',
        path: '/widgets',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: {
          type: 'array',
          items: { $ref: '#/components/schemas/WidgetResult' },
        },
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Widget.frames': {
        id: 'Widget.frames',
        method: 'GET',
        path: '/widgets/frames',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: ['ids'],
        query_param_schemas: {
          ids: { type: 'array', items: { type: 'integer' }, default: [] },
        },
        request_required: false,
        request_schema: null,
        response_schema: null,
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Widget.watch': {
        id: 'Widget.watch',
        method: 'GET',
        path: '/widgets/watch',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        response_transport: 'sse',
        stream_item_schema: {
          $ref: '#/components/schemas/WidgetResult',
        },
        success_status: '200',
        options: { stream: true, is_async: true },
        error_contract: {},
        related_methods: [],
      },
      'Widget.readme': {
        id: 'Widget.readme',
        method: 'GET',
        path: '/widgets/readme',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        response_transport: 'text',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Widget.download': {
        id: 'Widget.download',
        method: 'GET',
        path: '/widgets/download',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: { type: 'string', format: 'binary' },
        response_transport: 'binary',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Widget.remove': {
        id: 'Widget.remove',
        method: 'DELETE',
        path: '/widgets/{id}',
        summary: null,
        description: null,
        tags: [],
        path_params: ['id'],
        query_params: [],
        request_required: false,
        request_schema: null,
        response_schema: null,
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '204',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
      'Widget.search': {
        id: 'Widget.search',
        method: 'POST',
        path: '/widgets/search',
        summary: null,
        description: null,
        tags: [],
        path_params: [],
        query_params: [],
        request_required: true,
        request_schema: {
          type: 'object',
          properties: {
            workspace_path: { type: 'string' },
            query: { type: 'string' },
            status: {
              anyOf: [{ type: 'string' }, { type: 'null' }],
              default: null,
            },
            channels: {
              type: 'array',
              items: { type: 'string' },
              default: [],
            },
          },
          required: ['workspace_path', 'query'],
          additionalProperties: false,
        },
        response_schema: {
          type: 'array',
          items: { $ref: '#/components/schemas/WidgetResult' },
        },
        response_transport: 'json',
        stream_item_schema: null,
        success_status: '200',
        options: { stream: false },
        error_contract: {},
        related_methods: [],
      },
    },
    stacks: {
      [modelId]: {
        export_name: 'WidgetStack',
        model_name: 'Widget',
        module: 'demo.models',
        primary_model_id: modelId,
        model_ids: [modelId],
        constellation_ids: [],
        surface_ids: [],
        endpoint_ids: [
          'Widget.get',
          'Widget.maybe',
          'Widget.list',
          'Widget.frames',
          'Widget.watch',
          'Widget.readme',
          'Widget.download',
          'Widget.remove',
          'Widget.search',
        ],
        methods: {
          get: {
            endpoint_id: 'Widget.get',
            http_method: 'GET',
            path: '/widgets/{id}',
            path_params: ['id'],
            query_params: [],
            has_body: false,
          },
          maybe: {
            endpoint_id: 'Widget.maybe',
            http_method: 'GET',
            path: '/widgets/maybe',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          list: {
            endpoint_id: 'Widget.list',
            http_method: 'GET',
            path: '/widgets',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          frames: {
            endpoint_id: 'Widget.frames',
            http_method: 'GET',
            path: '/widgets/frames',
            path_params: [],
            query_params: ['ids'],
            query_param_schemas: {
              ids: { type: 'array', items: { type: 'integer' }, default: [] },
            },
            has_body: false,
          },
          watch: {
            endpoint_id: 'Widget.watch',
            http_method: 'GET',
            path: '/widgets/watch',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          readme: {
            endpoint_id: 'Widget.readme',
            http_method: 'GET',
            path: '/widgets/readme',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          download: {
            endpoint_id: 'Widget.download',
            http_method: 'GET',
            path: '/widgets/download',
            path_params: [],
            query_params: [],
            has_body: false,
          },
          remove: {
            endpoint_id: 'Widget.remove',
            http_method: 'DELETE',
            path: '/widgets/{id}',
            path_params: ['id'],
            query_params: [],
            has_body: false,
          },
          search: {
            endpoint_id: 'Widget.search',
            http_method: 'POST',
            path: '/widgets/search',
            path_params: [],
            query_params: [],
            has_body: true,
            request_schema: {
              type: 'object',
              properties: {
                workspace_path: { type: 'string' },
                query: { type: 'string' },
                status: {
                  anyOf: [{ type: 'string' }, { type: 'null' }],
                  default: null,
                },
                channels: {
                  type: 'array',
                  items: { type: 'string' },
                  default: [],
                },
              },
              required: ['workspace_path', 'query'],
              additionalProperties: false,
            },
            response_schema: {
              type: 'array',
              items: { $ref: '#/components/schemas/WidgetResult' },
            },
          },
        },
      },
    },
    exports: { WidgetStack: modelId },
    models: {
      [modelId]: {
        module: 'demo.models',
        name: 'Widget',
      },
    },
  });
}

function diagnosticText(diagnostics: readonly ts.Diagnostic[]): string {
  return diagnostics
    .map((diagnostic) => {
      const message = ts.flattenDiagnosticMessageText(
        diagnostic.messageText,
        '\n',
      );
      if (!diagnostic.file || diagnostic.start === undefined) return message;
      const position = diagnostic.file.getLineAndCharacterOfPosition(
        diagnostic.start,
      );
      return `${diagnostic.file.fileName}:${position.line + 1}:${
        position.character + 1
      } ${message}`;
    })
    .join('\n');
}

describe('generated declaration compilation', () => {
  it('preserves referenced JSON, stream, text, binary, and no-content results', async () => {
    const root = await fs.mkdtemp(
      path.join(os.tmpdir(), 'stackemic-generated-declarations-'),
    );
    const declarations = generateStackemicDeclarations(referencedArtifact());
    expect(declarations).not.toMatch(/\bany\b|as unknown as/);
    await fs.writeFile(
      path.join(root, 'stackemic.generated.d.ts'),
      declarations,
      'utf8',
    );
    await fs.writeFile(
      path.join(root, 'consumer.ts'),
      `
import { createStackemic, stackemic } from "stackemic";
import type { StackemicEventStream } from "@lunisticai/stackemic/browser";

const configured = createStackemic({
  baseUrl: "https://example.test",
  defaultHeaders: { Authorization: "Bearer token" },
  fetchImpl: globalThis.fetch,
  timeoutMs: 1_000,
  allowInsecureHttp: false,
  allowBodyOnGet: false,
});

const listed: Array<{
  id: number;
  screens: Array<{ name: string; title: string }>;
  label: string | null;
}> =
  await configured.WidgetStack.list();
const got: {
  id: number;
  screens: Array<{ name: string; title: string }>;
  label: string | null;
} =
  await configured.WidgetStack.get({ id: 1 });
const maybe: {
  id: number;
  screens: Array<{ name: string; title: string }>;
  label: string | null;
} | null =
  await configured.WidgetStack.maybe();
const streamed: StackemicEventStream<{
  id: number;
  screens: Array<{ name: string; title: string }>;
  label: string | null;
}> =
  await configured.WidgetStack.watch();
const text: string = await stackemic.WidgetStack.readme();
const binary: ArrayBuffer = await stackemic.WidgetStack.download();
const empty: undefined = await stackemic.WidgetStack.remove({ id: 1 });
type SearchInit = Parameters<typeof configured.WidgetStack.search>[0];
const searchRequest: SearchInit = {
  workspace_path: "/tmp/workspace",
  query: "needle",
};
const nullableSearchRequest: SearchInit = {
  workspace_path: "/tmp/workspace",
  query: "needle",
  status: null,
};
const valuedSearchRequest: SearchInit = {
  workspace_path: "/tmp/workspace",
  query: "needle",
  status: "ready",
};
const searched: Array<{
  id: number;
  screens: Array<{ name: string; title: string }>;
  label: string | null;
}> =
  await configured.WidgetStack.search(searchRequest);

const ids: readonly number[] = [1, 2];
await configured.WidgetStack.frames({ ids: [1, 2] });
await configured.client.request("Widget.frames", { query: { ids } });
configured.client.url("Widget.frames", { query: { ids: ["a", true] } });
// @ts-expect-error the items of a list query parameter are scalars
configured.client.url("Widget.frames", { query: { ids: [{ a: 1 }] } });
// @ts-expect-error the items of a list query parameter are not null
configured.client.url("Widget.frames", { query: { ids: [null] } });

void listed;
void got;
void maybe;
void streamed;
void text;
void binary;
void empty;
void searched;
void nullableSearchRequest;
void valuedSearchRequest;
`,
      'utf8',
    );

    const program = ts.createProgram({
      rootNames: [
        path.join(root, 'stackemic.generated.d.ts'),
        path.join(root, 'consumer.ts'),
      ],
      options: {
        strict: true,
        noEmit: true,
        skipLibCheck: false,
        target: ts.ScriptTarget.ES2020,
        module: ts.ModuleKind.ESNext,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        ignoreDeprecations: '6.0',
        baseUrl: PACKAGE_ROOT,
        paths: {
          '@lunisticai/stackemic/browser': ['./dist/browser.d.ts'],
          '@lunisticai/stackemic-tanstack': ['./node_modules/@lunisticai/stackemic-tanstack/dist/index.d.ts'],
        },
        lib: ['lib.es2020.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
        types: [],
      },
    });
    const diagnostics = ts.getPreEmitDiagnostics(program);

    expect(diagnosticText(diagnostics)).toBe('');
  }, 30_000);

  it('types the generated TanStack factory result exactly', async () => {
    const root = await fs.mkdtemp(
      path.join(os.tmpdir(), 'stackemic-generated-tanstack-'),
    );
    await fs.writeFile(
      path.join(root, 'stackemic.generated.d.ts'),
      generateStackemicDeclarations(referencedArtifact(), [StackemicTanstack]),
      'utf8',
    );
    await fs.writeFile(
      path.join(root, 'consumer.ts'),
      `
import { createStackemic } from "stackemic";

const configured = createStackemic();
const options = configured.helpers.queryOptions("Widget.list");
const same = configured.queryOptions("Widget.list");
const frames = configured.queryOptions("Widget.frames", { query: { ids: [1, 2] } });
const framesKey = configured.helpers.queryKey("Widget.frames", { query: { ids: [1, 2] } });
const listKey: typeof framesKey = ["stackemic", "Widget.frames", null, { ids: [1, 2] }];
void options;
void same;
void frames;
void listKey;
`,
      'utf8',
    );

    const program = ts.createProgram({
      rootNames: [
        path.join(root, 'stackemic.generated.d.ts'),
        path.join(root, 'consumer.ts'),
      ],
      options: {
        strict: true,
        noEmit: true,
        skipLibCheck: false,
        target: ts.ScriptTarget.ES2020,
        module: ts.ModuleKind.ESNext,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        ignoreDeprecations: '6.0',
        baseUrl: PACKAGE_ROOT,
        paths: {
          '@lunisticai/stackemic/browser': ['./dist/browser.d.ts'],
          '@lunisticai/stackemic-tanstack': ['./node_modules/@lunisticai/stackemic-tanstack/dist/index.d.ts'],
        },
        lib: ['lib.es2020.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
        types: [],
      },
    });

    expect(diagnosticText(ts.getPreEmitDiagnostics(program))).toBe('');
  }, 30_000);

  it('compiles packaged WebMCP, TanStack, and independent plugins together', async () => {
    const root = await fs.mkdtemp(
      path.join(os.tmpdir(), 'stackemic-client-plugin-composition-'),
    );
    await fs.writeFile(
      path.join(root, 'consumer.ts'),
      `
import { createStackemicClient } from "@lunisticai/stackemic/browser";
import type { StackemicClientArtifacts } from "@lunisticai/stackemic/browser";
import type { StackemicClientPlugin } from "@lunisticai/stackemic/sdk";
import { webmcp } from "@lunisticai/stackemic-webmcp";
import { StackemicTanstack } from "@lunisticai/stackemic-tanstack";

const artifact = {
  version: 3,
  generated_at: "2026-01-01T00:00:00Z",
  application: { id: "consumer", root: "/tmp/consumer" },
  applications: {},
  base_url: "/api",
  endpoints: {},
  stacks: {},
  exports: {},
  models: {},
  schemas: {},
  client_surfaces: { webmcp: { version: 1, surfaces: { default: { tools: [] } } } },
} as const;

const independent: StackemicClientPlugin<StackemicClientArtifacts, { example: boolean }> = {
  name: "independent",
  create: () => ({ example: true }),
};

const webmcpBundle = createStackemicClient(artifact, { plugins: [webmcp()] as const });
const tanstackBundle = createStackemicClient(artifact, { plugins: [StackemicTanstack] as const });
const combinedBundle = createStackemicClient(artifact, {
  plugins: [webmcp(), StackemicTanstack] as const,
});
const independentBundle = createStackemicClient(artifact, {
  plugins: [independent] as const,
});

webmcpBundle.webmcp;
tanstackBundle.queryOptions;
combinedBundle.webmcp;
combinedBundle.queryOptions;
const example: boolean = independentBundle.example;
void example;
`,
      'utf8',
    );

    const program = ts.createProgram({
      rootNames: [path.join(root, 'consumer.ts')],
      options: {
        strict: true,
        noEmit: true,
        skipLibCheck: false,
        target: ts.ScriptTarget.ES2020,
        module: ts.ModuleKind.ESNext,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        ignoreDeprecations: '6.0',
        baseUrl: PACKAGE_ROOT,
        paths: {
          '@lunisticai/stackemic/browser': ['./dist/browser.d.ts'],
          '@lunisticai/stackemic/sdk': ['./dist/sdk/index.d.ts'],
          '@lunisticai/stackemic-webmcp': ['./node_modules/@lunisticai/stackemic-webmcp/dist/index.d.ts'],
          '@lunisticai/stackemic-tanstack': ['./node_modules/@lunisticai/stackemic-tanstack/dist/index.d.ts'],
        },
        lib: ['lib.es2020.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
        types: [],
      },
    });

    expect(diagnosticText(ts.getPreEmitDiagnostics(program))).toBe('');
  }, 30_000);

  it('types preserved application stack namespaces from the root artifact', async () => {
    const root = await fs.mkdtemp(
      path.join(os.tmpdir(), 'stackemic-generated-applications-'),
    );
    const child = structuredClone(referencedArtifact()) as any;
    child.application = { id: 'billing-project', root: '/tmp/billing' };
    child.base_url = '/apps/billing';
    const composite = makeStrictArtifact({
      application: { id: 'root-project', root: '/tmp/root' },
      applications: {
        billing: {
          mode: 'preserve',
          mount_path: '/apps/billing',
          project_key: 'billing-project',
          source_project_key: 'billing-project',
          artifacts: child,
        },
      } as any,
    });
    await fs.writeFile(
      path.join(root, 'stackemic.generated.d.ts'),
      generateStackemicDeclarations(composite),
      'utf8',
    );
    await fs.writeFile(
      path.join(root, 'consumer.ts'),
      `
import { apps, createStackemic } from "stackemic";

const listed: Array<{ id: number; label: string | null }> =
  await apps.billing.WidgetStack.list();
const configured = createStackemic({ baseUrl: "https://example.test/api" });
const got: { id: number; label: string | null } =
  await configured.apps.billing.WidgetStack.get({ id: 1 });
void listed;
void got;
`,
      'utf8',
    );

    const program = ts.createProgram({
      rootNames: [
        path.join(root, 'stackemic.generated.d.ts'),
        path.join(root, 'consumer.ts'),
      ],
      options: {
        strict: true,
        noEmit: true,
        skipLibCheck: false,
        target: ts.ScriptTarget.ES2020,
        module: ts.ModuleKind.ESNext,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        ignoreDeprecations: '6.0',
        baseUrl: PACKAGE_ROOT,
        paths: {
          '@lunisticai/stackemic/browser': ['./dist/browser.d.ts'],
          '@lunisticai/stackemic-tanstack': ['./node_modules/@lunisticai/stackemic-tanstack/dist/index.d.ts'],
        },
        lib: ['lib.es2020.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
        types: [],
      },
    });

    expect(diagnosticText(ts.getPreEmitDiagnostics(program))).toBe('');
  }, 30_000);
});
