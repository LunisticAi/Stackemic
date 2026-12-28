import { assertStrictArtifactV3, contractArtifacts } from './strict.js';
import {
  generatedClientBindingNames,
  isJavaScriptIdentifier,
  quoteModuleSpecifier,
  validatePluginDescriptors,
} from './sdk/generation.js';
import type { StackemicClientPlugin } from './sdk/plugin.js';
import type { StackemicClientArtifacts } from './types.js';

function sanitizeIdentifier(value: string): string {
  if (/^[A-Za-z_][A-Za-z0-9_]*$/.test(value)) return value;
  const cleaned = value.replace(/[^0-9A-Za-z_]/g, '_');
  return cleaned.replace(/^([0-9])/, '_$1');
}

function typeLiteral(value: unknown, indent = 2): string {
  const nextIndent = indent + 2;
  const pad = ' '.repeat(indent);
  const nextPad = ' '.repeat(nextIndent);

  if (value === null) return 'null';
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number' || typeof value === 'boolean')
    return JSON.stringify(value);
  if (Array.isArray(value)) {
    if (!value.length) return 'readonly []';
    return [
      'readonly [',
      ...value.map((entry) => `${nextPad}${typeLiteral(entry, nextIndent)},`),
      `${pad}]`,
    ].join('\n');
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>);
    if (!entries.length) return '{}';
    return [
      '{',
      ...entries.map(
        ([key, entry]) =>
          `${nextPad}readonly ${JSON.stringify(key)}: ${typeLiteral(entry, nextIndent)}`
      ),
      `${pad}}`,
    ].join('\n');
  }
  return 'unknown';
}

interface DeclarationExportEntry {
  identifier: string;
  type: string;
}

function collectDeclarationExportEntries(
  payload: StackemicClientArtifacts,
  pluginExportNames: readonly string[],
  generatedBindings: ReadonlySet<string>
): DeclarationExportEntry[] {
  const entries: DeclarationExportEntry[] = [];
  const usedIdentifiers = new Set<string>([
    'client',
    'stacks',
    'models',
    'schemas',
    'apps',
    'plugin',
    'stackemic',
    'createStackemic',
    'default',
  ]);
  for (const binding of generatedBindings) {
    usedIdentifiers.add(binding);
  }

  for (const [alias, stackId] of Object.entries(payload.exports)) {
    const identifier = sanitizeIdentifier(alias);
    if (!isJavaScriptIdentifier(identifier)) {
      throw new Error(
        `Invalid JavaScript identifier for stack export alias: ${alias}`
      );
    }
    if (usedIdentifiers.has(identifier)) {
      throw new Error(
        `Stackemic export aliases collide after identifier normalization: ${alias}`
      );
    }
    usedIdentifiers.add(identifier);
    entries.push({
      identifier,
      type: `StackemicGeneratedBundle["stacks"][${JSON.stringify(stackId)}]`,
    });
  }

  for (const identifier of pluginExportNames) {
    if (usedIdentifiers.has(identifier)) {
      throw new Error(
        `Generated export collides after identifier normalization: ${identifier}`
      );
    }
    usedIdentifiers.add(identifier);
    entries.push({
      identifier,
      type: `StackemicGeneratedBundle[${JSON.stringify(identifier)}]`,
    });
  }

  return entries.sort((a, b) => a.identifier.localeCompare(b.identifier));
}

function pluginTypeResult(
  plugin: StackemicClientPlugin,
  index: number
): string {
  const alias = `__StackemicGeneratedPluginResult${index}`;
  const typeArguments = (plugin.generation?.resultType.typeArguments ?? []).map(
    (argument) => {
      if (argument === 'endpointMap') return 'StackemicGeneratedEndpointMap';
      return 'StackemicGeneratedArtifacts["schemas"]';
    }
  );
  return `${alias}${typeArguments.length ? `<${typeArguments.join(', ')}>` : ''}`;
}

// Declarations of the generated client module, indented for an ambient module block.
function clientModuleDeclarations(
  raw: unknown,
  plugins: readonly StackemicClientPlugin[]
): string[] {
  assertStrictArtifactV3(raw);
  const payload = contractArtifacts(raw);
  validatePluginDescriptors(plugins, payload);
  const pluginExportNames = plugins.flatMap(
    (plugin) => plugin.generation?.exports ?? []
  );
  const exportEntries = collectDeclarationExportEntries(
    payload,
    pluginExportNames,
    generatedClientBindingNames(plugins)
  );

  const pluginImports = plugins
    .map((plugin, index) => {
      const resultType = plugin.generation?.resultType;
      if (!resultType) return null;
      return {
        line: `    ${resultType.exportName} as __StackemicGeneratedPluginResult${index},`,
        module: quoteModuleSpecifier(resultType.module),
      };
    })
    .filter((entry): entry is NonNullable<typeof entry> => entry !== null);

  const pluginResultTypes = plugins
    .map((plugin, index) =>
      plugin.generation ? pluginTypeResult(plugin, index) : null
    )
    .filter((entry): entry is string => entry !== null);
  const pluginResult = pluginResultTypes.length
    ? pluginResultTypes.join(' & ')
    : 'undefined';

  return [
    '  import type {',
    '    StackemicClientBundle,',
    '    StackemicClientOptions,',
    '    StackemicRuntimeEndpointMap,',
    '  } from "@stackemic/typescript/browser"',
    ...(payload.peer_routes && Object.keys(payload.peer_routes).length > 0
      ? [
          '  import type { StackemicPeerClient as __StackemicPeerClient } from "@stackemic/typescript/peer"',
        ]
      : []),
    ...pluginImports.flatMap((entry) => [
      '  import type {',
      entry.line,
      `  } from ${entry.module}`,
    ]),
    '',
    '  export type StackemicGeneratedArtifacts =',
    typeLiteral(payload, 2),
    '',
    '  export type StackemicGeneratedEndpointMap = StackemicRuntimeEndpointMap<StackemicGeneratedArtifacts>',
    `  export type StackemicGeneratedBundle = StackemicClientBundle<StackemicGeneratedArtifacts, ${pluginResult}>`,
    '',
    '  export function createStackemic(options?: StackemicClientOptions): StackemicGeneratedBundle',
    '  export const stackemic: StackemicGeneratedBundle',
    '  export const client: StackemicGeneratedBundle["client"]',
    ...(payload.peer_routes && Object.keys(payload.peer_routes).length > 0
      ? [
          '  export interface StackemicPeerClient extends __StackemicPeerClient<StackemicGeneratedArtifacts, StackemicGeneratedBundle> {}',
          '  export const stackemicArtifacts: StackemicGeneratedArtifacts',
        ]
      : []),
    '  export const apps: StackemicGeneratedBundle["apps"]',
    ...exportEntries.map(
      (entry) => `  export const ${entry.identifier}: ${entry.type}`
    ),
    '  export default stackemic',
  ];
}

const DECLARATION_HEADER =
  '/* Generated by stackemic-client. Do not edit by hand. */';

/** Ambient declarations for the `stackemic` and `virtual:stackemic` module names. */
export function generateStackemicDeclarations(
  raw: unknown,
  plugins: readonly StackemicClientPlugin[] = []
): string {
  const lines = [
    DECLARATION_HEADER,
    'declare module "stackemic" {',
    ...clientModuleDeclarations(raw, plugins),
    '}',
    '',
    'declare module "virtual:stackemic" {',
    '  export * from "stackemic"',
    '  export { default } from "stackemic"',
    '}',
    '',
  ];

  return `${lines.join('\n')}\n`;
}

/** Declarations for a client module that `stackemic-client sync --emit-module` writes. */
export function generateStackemicModuleDeclarations(
  raw: unknown,
  plugins: readonly StackemicClientPlugin[] = []
): string {
  const body = clientModuleDeclarations(raw, plugins)
    .join('\n')
    .split('\n')
    .map((line) => (line.startsWith('  ') ? line.slice(2) : line));
  return `${[DECLARATION_HEADER, ...body, ''].join('\n')}\n`;
}
