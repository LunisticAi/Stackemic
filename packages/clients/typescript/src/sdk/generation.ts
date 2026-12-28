import type { StackemicClientArtifacts } from '../types.js';
import type { StackemicClientPlugin } from './plugin.js';

export type StackemicPluginTypeArgument = 'endpointMap' | 'schemas';

export interface PluginGeneration {
  readonly exports: readonly string[];
  readonly resultType: {
    readonly module: string;
    readonly exportName: string;
    readonly typeArguments: readonly StackemicPluginTypeArgument[];
  };
}

const CORE_BUNDLE_EXPORTS = new Set([
  'client',
  'stacks',
  'models',
  'schemas',
  'apps',
  'connection',
  'plugin',
  'stackemic',
  'createStackemic',
  'default',
]);

const RESERVED_IDENTIFIERS = new Set([
  'arguments', 'as', 'await', 'break', 'case', 'catch', 'class', 'const', 'continue',
  'debugger', 'default', 'delete', 'do', 'else', 'enum', 'export', 'extends',
  'eval', 'false', 'finally', 'for', 'function', 'if', 'implements', 'import',
  'in', 'instanceof', 'interface', 'let', 'new', 'null', 'package', 'private',
  'protected', 'public', 'return', 'static', 'super', 'switch', 'this', 'throw',
  'true', 'try', 'typeof', 'var', 'void', 'while', 'with', 'yield',
]);

export function isJavaScriptIdentifier(value: unknown): value is string {
  return (
    typeof value === 'string'
    && /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(value)
    && !RESERVED_IDENTIFIERS.has(value)
  );
}

function assertIdentifier(value: unknown, label: string): asserts value is string {
  if (!isJavaScriptIdentifier(value)) {
    throw new Error(`Invalid JavaScript identifier for ${label}: ${String(value)}`);
  }
}

function assertModuleSpecifier(value: unknown, label: string): asserts value is string {
  if (typeof value !== 'string' || value.trim().length === 0) {
    throw new Error(`Invalid module specifier for ${label}`);
  }
}

function assertJsonValue(value: unknown, label: string, ancestors: Set<object>): void {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return;
  if (typeof value === 'number') {
    if (Number.isFinite(value)) return;
    throw new Error(`Invalid JSON value for ${label}`);
  }
  if (typeof value !== 'object') {
    throw new Error(`Invalid JSON value for ${label}`);
  }
  const prototype = Object.getPrototypeOf(value);
  if (prototype !== Object.prototype && prototype !== null && !Array.isArray(value)) {
    throw new Error(`Invalid JSON value for ${label}`);
  }
  if (ancestors.has(value)) throw new Error(`Cyclic JSON value for ${label}`);
  ancestors.add(value);
  if (Array.isArray(value)) {
    value.forEach((entry, index) => assertJsonValue(entry, `${label}[${index}]`, ancestors));
  } else {
    for (const [key, entry] of Object.entries(value)) {
      assertJsonValue(entry, `${label}.${key}`, ancestors);
    }
  }
  ancestors.delete(value);
}

export function jsonLiteral(value: unknown, label: string): string {
  assertJsonValue(value, label, new Set<object>());
  const encoded = JSON.stringify(value);
  if (encoded === undefined) throw new Error(`Invalid JSON value for ${label}`);
  return encoded;
}

export function quoteModuleSpecifier(module: string): string {
  assertModuleSpecifier(module, 'module');
  return JSON.stringify(module);
}

export function validatePluginDescriptor(
  plugin: Pick<StackemicClientPlugin, 'name' | 'generatedImport' | 'generation'>,
  artifacts: Pick<StackemicClientArtifacts, 'exports'>,
): void {
  if (typeof plugin.name !== 'string' || plugin.name.trim().length === 0) {
    throw new Error('Stackemic client plugin name must be a non-empty string');
  }

  const generatedImport = plugin.generatedImport;
  if (generatedImport) {
    assertModuleSpecifier(generatedImport.module, `${plugin.name}.generatedImport.module`);
    assertIdentifier(generatedImport.exportName, `${plugin.name}.generatedImport.exportName`);
    if (generatedImport.arguments !== undefined) {
      if (!Array.isArray(generatedImport.arguments)) {
        throw new Error(`Invalid generated import arguments for plugin: ${plugin.name}`);
      }
      generatedImport.arguments.forEach((value, index) => {
        jsonLiteral(value, `${plugin.name}.generatedImport.arguments[${index}]`);
      });
    }
  }

  const generation = plugin.generation;
  if (!generation) return;
  if (!Array.isArray(generation.exports)) {
    throw new Error(`Invalid generated exports for plugin: ${plugin.name}`);
  }
  const coreExports = new Set([
    ...CORE_BUNDLE_EXPORTS,
    ...Object.keys(artifacts.exports),
  ]);
  const seen = new Set<string>();
  for (const exportName of generation.exports) {
    assertIdentifier(exportName, `${plugin.name}.generation.exports`);
    if (seen.has(exportName)) {
      throw new Error(`Duplicate generated export for plugin ${plugin.name}: ${exportName}`);
    }
    if (coreExports.has(exportName)) {
      throw new Error(`Generated export collides with reserved client member: ${exportName}`);
    }
    seen.add(exportName);
  }

  const resultType = generation.resultType;
  if (!resultType || typeof resultType !== 'object') {
    throw new Error(`Invalid result type descriptor for plugin: ${plugin.name}`);
  }
  assertModuleSpecifier(resultType.module, `${plugin.name}.generation.resultType.module`);
  assertIdentifier(resultType.exportName, `${plugin.name}.generation.resultType.exportName`);
  if (!Array.isArray(resultType.typeArguments)) {
    throw new Error(`Invalid result type arguments for plugin: ${plugin.name}`);
  }
  const typeArguments = new Set<StackemicPluginTypeArgument>();
  for (const typeArgument of resultType.typeArguments) {
    if (typeArgument !== 'endpointMap' && typeArgument !== 'schemas') {
      throw new Error(`Invalid result type argument for plugin ${plugin.name}: ${String(typeArgument)}`);
    }
    if (typeArguments.has(typeArgument)) {
      throw new Error(`Duplicate result type argument for plugin ${plugin.name}: ${typeArgument}`);
    }
    typeArguments.add(typeArgument);
  }
}

export function validatePluginDescriptors(
  plugins: readonly Pick<StackemicClientPlugin, 'name' | 'generatedImport' | 'generation'>[] | undefined,
  artifacts: Pick<StackemicClientArtifacts, 'exports'>,
): void {
  const names = new Set<string>();
  const generatedExports = new Set<string>();
  const generatedBindings = generatedClientBindingNames(plugins);
  for (const plugin of plugins ?? []) {
    if (!plugin || typeof plugin !== 'object') {
      throw new Error('Invalid Stackemic client plugin');
    }
    if (names.has(plugin.name)) {
      throw new Error(`Duplicate Stackemic client plugin name: ${plugin.name}`);
    }
    names.add(plugin.name);
    validatePluginDescriptor(plugin, artifacts);
    for (const exportName of plugin.generation?.exports ?? []) {
      if (generatedBindings.has(exportName)) {
        throw new Error(`Generated export collides with generated client binding: ${exportName}`);
      }
      if (generatedExports.has(exportName)) {
        throw new Error(`Duplicate generated plugin export: ${exportName}`);
      }
      generatedExports.add(exportName);
    }
  }
}

export function generatedExportNames(
  plugins: readonly Pick<StackemicClientPlugin, 'generation'>[] | undefined,
): string[] {
  return (plugins ?? []).flatMap((plugin) => plugin.generation?.exports ?? []);
}

export function generatedClientBindingNames(
  plugins: readonly unknown[] | undefined,
): Set<string> {
  const names = new Set<string>([
    'createStackemicClient',
    '__stackemicArtifacts',
  ]);
  for (const [index] of (plugins ?? []).entries()) {
    names.add(`__stackemicClientPlugin${index}`);
    names.add(`__StackemicGeneratedPluginResult${index}`);
  }
  return names;
}

export const stackemicCoreBundleExports = CORE_BUNDLE_EXPORTS;
