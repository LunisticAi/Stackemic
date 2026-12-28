import { createWebSocketSubscription } from './websocket.js';
import type { StackemicWebSocketMethod, StackemicSubscriptionOptions } from './websocket.js';
import { createClientFactory } from './runtime.js';
import type {
  StackemicClientArtifacts,
  StackemicMethodArtifact,
  StackemicStackArtifact
} from './types.js';
import type {
  StackemicClient as StackemicTypedClient,
  StackemicMethodOptions,
  StackemicMethodWithTypes,
  StackemicClientOptions,
  StackemicEndpointResult,
  StackemicHttpConnection,
  StackemicSchemaType
} from './runtime.js';
import type {
  StackemicClientPlugin,
  StackemicClientPluginInput,
  StackemicClientOptionsWithPlugins,
  StackemicRuntimeEndpointMap,
} from './sdk/plugin.js';
import {
  stackemicCoreBundleExports,
  validatePluginDescriptor,
} from './sdk/generation.js';
import { assertStrictArtifactV3, toRuntimeEndpointMap } from './strict.js';
export { assertStrictArtifactV3 } from './strict.js';
export type { StackemicRuntimeEndpointMap } from './sdk/plugin.js';

/*** Type helpers ***/

type StackemicClientPluginConstraint = {
  name: string;
  create: (...args: never[]) => unknown;
};

type StackemicPluginValue<
  TPluginInput
> =
  TPluginInput extends { create: (...args: never[]) => infer TValue }
    ? NonNullable<TValue>
    : unknown;

type UnionToIntersection<T> =
  (T extends unknown ? (value: T) => void : never) extends (value: infer TIntersection) => void
    ? TIntersection
    : never;

type StackemicPluginsValue<
  TPlugins extends readonly StackemicClientPluginConstraint[]
> = TPlugins extends readonly []
  ? undefined
  : UnionToIntersection<StackemicPluginValue<TPlugins[number]>>;

type StackemicModelId<TArtifacts extends StackemicClientArtifacts> = keyof TArtifacts['stacks'] & string;

type StackemicMethodsFor<
  TArtifacts extends StackemicClientArtifacts,
  TModelId extends StackemicModelId<TArtifacts>
> = TArtifacts['stacks'][TModelId]['methods'];

type StackemicMethodName<
  TArtifacts extends StackemicClientArtifacts,
  TModelId extends StackemicModelId<TArtifacts>
> = keyof StackemicMethodsFor<TArtifacts, TModelId> & string;

type StackemicMethodMeta<
  TArtifacts extends StackemicClientArtifacts,
  TModelId extends StackemicModelId<TArtifacts>,
  TMethod extends StackemicMethodName<TArtifacts, TModelId>
> = StackemicMethodsFor<TArtifacts, TModelId>[TMethod];

type EndpointIdForMethod<
  TArtifacts extends StackemicClientArtifacts,
  TModelId extends StackemicModelId<TArtifacts>,
  TMethod extends StackemicMethodName<TArtifacts, TModelId>
> = StackemicMethodMeta<TArtifacts, TModelId, TMethod>['endpoint_id'] & keyof StackemicRuntimeEndpointMap<TArtifacts> & string;

type StackemicMethodPathParams<TMeta extends StackemicMethodArtifact> =
  TMeta['path_params'][number] extends never
    ? {}
    : { [Key in TMeta['path_params'][number]]: string | number };

type StackemicMethodQueryParamValue<
  TMeta extends StackemicMethodArtifact,
  TSchemas,
  Key extends TMeta['query_params'][number]
> = Key extends keyof NonNullable<TMeta['query_param_schemas']>
  ? StackemicSchemaType<NonNullable<TMeta['query_param_schemas']>[Key], TSchemas>
  : string | number | boolean | null | undefined;

type StackemicMethodRequiredQueryParam<TMeta extends StackemicMethodArtifact> =
  | (TMeta['required_query_params'] extends readonly (infer Key)[]
    ? Extract<Key, TMeta['query_params'][number]>
    : never)
  | (TMeta['request_schema'] extends { readonly required: readonly (infer Key)[] }
    ? Extract<Key, TMeta['query_params'][number]>
    : never);

type StackemicMethodOptionalQueryParam<TMeta extends StackemicMethodArtifact> = Exclude<
  TMeta['query_params'][number],
  StackemicMethodRequiredQueryParam<TMeta>
>;

type StackemicMethodQueryParams<
  TMeta extends StackemicMethodArtifact,
  TSchemas
> =
  TMeta['query_params'][number] extends never
    ? {}
    : {
      [Key in StackemicMethodRequiredQueryParam<TMeta>]-?:
      StackemicMethodQueryParamValue<TMeta, TSchemas, Key>
    } & {
      [Key in StackemicMethodOptionalQueryParam<TMeta>]?:
      StackemicMethodQueryParamValue<TMeta, TSchemas, Key>
    };

type StackemicMethodBodyPayload<
  TMeta extends StackemicMethodArtifact,
  TSchemas
> =
  TMeta['has_body'] extends true
    ? StackemicSchemaType<TMeta['request_schema'], TSchemas> extends infer TBody
      ? unknown extends TBody
        ? Record<string, unknown>
        : TBody extends Record<string, unknown>
          ? TBody
          : Record<string, unknown>
      : Record<string, unknown>
    : {};

type Simplify<T> = { [Key in keyof T]: T[Key] } & {};

type StackemicMethodInitByIds<
  TArtifacts extends StackemicClientArtifacts,
  TModelId extends StackemicModelId<TArtifacts>,
  TMethod extends StackemicMethodName<TArtifacts, TModelId>
> = Simplify<
  StackemicMethodPathParams<StackemicMethodMeta<TArtifacts, TModelId, TMethod>> &
  StackemicMethodQueryParams<
    StackemicMethodMeta<TArtifacts, TModelId, TMethod>,
    TArtifacts['schemas']
  > &
  StackemicMethodBodyPayload<
    StackemicMethodMeta<TArtifacts, TModelId, TMethod>,
    TArtifacts['schemas']
  >
>;

type StackemicMethodResultByIds<
  TArtifacts extends StackemicClientArtifacts,
  TModelId extends StackemicModelId<TArtifacts>,
  TMethod extends StackemicMethodName<TArtifacts, TModelId>
> = StackemicEndpointResult<
  StackemicRuntimeEndpointMap<TArtifacts>,
  EndpointIdForMethod<TArtifacts, TModelId, TMethod>,
  TArtifacts['schemas']
>;

type StackemicStackFacade<
  TArtifacts extends StackemicClientArtifacts,
  TModelId extends StackemicModelId<TArtifacts>
> = (TArtifacts['models'][TModelId] extends infer Metadata ? Metadata : unknown) & {
  [Method in StackemicMethodName<TArtifacts, TModelId>]: TArtifacts['endpoints'][EndpointIdForMethod<TArtifacts, TModelId, Method>]['method'] extends 'WEBSOCKET'
    ? StackemicWebSocketMethod<StackemicMethodInitByIds<TArtifacts, TModelId, Method>, StackemicMethodResultByIds<TArtifacts, TModelId, Method>>
    : StackemicMethodWithTypes<
    StackemicMethodInitByIds<TArtifacts, TModelId, Method>,
    StackemicMethodResultByIds<TArtifacts, TModelId, Method>
  >;
};

type StackemicRuntimeStackMap<TArtifacts extends StackemicClientArtifacts> = {
  [ModelId in StackemicModelId<TArtifacts>]: StackemicStackFacade<TArtifacts, ModelId>;
};

type StackemicExportName<TArtifacts extends StackemicClientArtifacts> = keyof TArtifacts['exports'] & string;

type StackemicExportedStacks<TArtifacts extends StackemicClientArtifacts> = {
  [ExportName in StackemicExportName<TArtifacts>]: StackemicStackFacade<
    TArtifacts,
    TArtifacts['exports'][ExportName] & StackemicModelId<TArtifacts>
  >;
};

type StackemicPluginResult<TPlugin> = TPlugin extends undefined ? {} : TPlugin;

type StackemicApplicationBundles<TArtifacts extends StackemicClientArtifacts> = {
  [ApplicationName in keyof TArtifacts['applications'] as
    TArtifacts['applications'][ApplicationName] extends {
      readonly mode: 'preserve';
      readonly artifacts: StackemicClientArtifacts;
    }
      ? ApplicationName
      : never]: TArtifacts['applications'][ApplicationName] extends {
        readonly artifacts: infer TChildArtifacts extends StackemicClientArtifacts;
      }
        ? StackemicClientBundle<TChildArtifacts, undefined>
        : never;
};

export type StackemicClientBundle<
  TArtifacts extends StackemicClientArtifacts,
  TPlugin
> = {
  client: StackemicTypedClient<
    StackemicRuntimeEndpointMap<TArtifacts>,
    TArtifacts['schemas']
  >;
  stacks: StackemicRuntimeStackMap<TArtifacts>;
  models: TArtifacts['models'];
  schemas: TArtifacts['schemas'];
  apps: StackemicApplicationBundles<TArtifacts>;
  /** Runtime connection state of the root client, from its requests. */
  connection: StackemicHttpConnection;
  plugin: TPlugin extends undefined ? undefined : TPlugin;
} & StackemicExportedStacks<TArtifacts> & StackemicPluginResult<TPlugin>;

export type StackemicMethodInit<
  TArtifacts extends StackemicClientArtifacts,
  TExportName extends StackemicExportName<TArtifacts>,
  TMethodName extends keyof TArtifacts['stacks'][TArtifacts['exports'][TExportName]]['methods'] & string
> = StackemicMethodInitByIds<
  TArtifacts,
  TArtifacts['exports'][TExportName] & StackemicModelId<TArtifacts>,
  TMethodName
>;

export type StackemicMethodResult<
  TArtifacts extends StackemicClientArtifacts,
  TExportName extends StackemicExportName<TArtifacts>,
  TMethodName extends keyof TArtifacts['stacks'][TArtifacts['exports'][TExportName]]['methods'] & string
> = StackemicMethodResultByIds<
  TArtifacts,
  TArtifacts['exports'][TExportName] & StackemicModelId<TArtifacts>,
  TMethodName
>;

function normaliseMethodOptions(options?: StackemicMethodOptions): Record<string, unknown> {
  if (!options) return {};
  const {
    body: _body,
    method: _method,
    pathParams: _pathParams,
    query: _query,
    ...requestOptions
  } = options as StackemicMethodOptions & {
    body?: unknown;
    method?: unknown;
    pathParams?: unknown;
    query?: unknown;
  };
  return requestOptions;
}

function normaliseInit(
  meta: StackemicMethodArtifact,
  arg: any,
  options?: StackemicMethodOptions,
): any {
  const requestOptions = normaliseMethodOptions(options);
  if (arg == null) {
    return Object.keys(requestOptions).length ? requestOptions : undefined;
  }
  if (typeof arg === 'string' || typeof arg === 'number') {
    const p = (meta.path_params || []) as readonly string[];
    if (p.length === 1) {
      return { ...requestOptions, pathParams: { [p[0]]: arg } };
    }
  }
  if (Array.isArray(arg)) {
    if ((meta as any).has_body) return { ...requestOptions, body: arg };
    return arg;
  }
  if (typeof arg !== 'object') return arg;
  const out: any = { ...requestOptions };
  const pset = new Set<string>(meta.path_params || []);
  const qset = new Set<string>(meta.query_params || []);
  const pathParams: any = {};
  const query: any = {};
  const body: any = {};
  for (const [k, v] of Object.entries(arg)) {
    if (pset.has(k)) {
      pathParams[k] = v;
      continue;
    }
    if (qset.has(k)) {
      query[k] = v;
      continue;
    }
    body[k] = v;
  }
  if (Object.keys(pathParams).length) out.pathParams = pathParams;
  if (Object.keys(query).length) out.query = query;
  if ((meta as any).has_body && Object.keys(body).length) out.body = body;
  return out;
}

function namespaceAliases(alias: string): string[] {
  if (!alias) return [];
  const names = new Set<string>([alias]);
  if (alias.endsWith('s')) {
    const singular = alias.slice(0, -1);
    if (singular) names.add(singular);
  } else {
    names.add(`${alias}s`);
  }
  return Array.from(names);
}

function attachIfMissing(target: Record<string, any>, name: string, value: any): void {
  if (!name || name.startsWith('_')) return;
  if (Object.prototype.hasOwnProperty.call(target, name)) return;
  target[name] = value;
}

function applicationBaseUrl(parentBaseUrl: unknown, fallback: string): string {
  if (typeof parentBaseUrl !== 'string' || !/^https?:\/\//i.test(parentBaseUrl)) {
    return fallback;
  }
  const parent = new URL(parentBaseUrl);
  return new URL(fallback, `${parent.protocol}//${parent.host}`).toString().replace(/\/$/, '');
}

function applicationClientOptions(
  options: StackemicClientOptions | undefined,
  baseUrl: string
): StackemicClientOptions {
  return {
    baseUrl,
    fetchImpl: options?.fetchImpl,
    defaultHeaders: options?.defaultHeaders,
    timeoutMs: options?.timeoutMs,
    allowInsecureHttp: options?.allowInsecureHttp,
    allowBodyOnGet: options?.allowBodyOnGet,
    idempotencyKeyFactory: options?.idempotencyKeyFactory,
    interceptors: options?.interceptors,
    websocket: options?.websocket,
    startup: options?.startup,
    retry: options?.retry
  };
}

function preflightPlugins(
  artifacts: StackemicClientArtifacts,
  plugins: readonly StackemicClientPlugin[],
): void {
  const names = new Set<string>();
  const generatedExports = new Set<string>();
  for (const plugin of plugins) {
    if (!plugin || typeof plugin !== 'object') {
      throw new Error('Invalid Stackemic client plugin');
    }
    if (names.has(plugin.name)) {
      throw new Error(`Duplicate Stackemic client plugin name: ${plugin.name}`);
    }
    names.add(plugin.name);
    validatePluginDescriptor(plugin, artifacts);
    for (const exportName of plugin.generation?.exports ?? []) {
      if (generatedExports.has(exportName)) {
        throw new Error(`Duplicate generated plugin export: ${exportName}`);
      }
      generatedExports.add(exportName);
    }
  }
  for (const plugin of plugins) {
    plugin.validateArtifacts?.(artifacts);
  }
}

function createPluginValue(
  artifacts: StackemicClientArtifacts,
  client: unknown,
  plugins: readonly StackemicClientPlugin[],
): Record<string, unknown> | undefined {
  const reserved = new Set([
    ...stackemicCoreBundleExports,
    ...Object.keys(artifacts.exports),
  ]);
  const result: Record<string, unknown> = {};
  const seen = new Set<string>();
  let hasValue = false;
  for (const plugin of plugins) {
    const value = plugin.create({ artifacts, client } as never);
    if (value == null) continue;
    if (typeof value !== 'object' || Array.isArray(value)) {
      throw new Error(`Stackemic client plugin must return an object: ${plugin.name}`);
    }
    for (const key of Object.keys(value)) {
      if (reserved.has(key)) {
        throw new Error(`Plugin result collides with reserved client member: ${key}`);
      }
      if (seen.has(key)) {
        throw new Error(`Duplicate plugin result key: ${key}`);
      }
      seen.add(key);
      result[key] = (value as Record<string, unknown>)[key];
      hasValue = true;
    }
  }
  return hasValue ? result : undefined;
}

export function createStackemicClient<
  const TArtifacts extends StackemicClientArtifacts,
  const TPlugins extends readonly StackemicClientPluginConstraint[] = []
>(
  artifacts: TArtifacts,
  options?: StackemicClientOptionsWithPlugins<TArtifacts, TPlugins>
): StackemicClientBundle<TArtifacts, StackemicPluginsValue<TPlugins>>;
export function createStackemicClient(
  artifacts: StackemicClientArtifacts,
  options?: StackemicClientOptions & { plugins?: readonly StackemicClientPlugin[] }
): unknown {
  assertStrictArtifactV3(artifacts);
  const pluginEntries = options?.plugins ?? [];
  preflightPlugins(artifacts, pluginEntries);
  const runtimeEndpointMap = toRuntimeEndpointMap(artifacts);
  const clientFactory = createClientFactory<
    StackemicRuntimeEndpointMap<typeof artifacts>,
    typeof artifacts.schemas
  >(runtimeEndpointMap as StackemicRuntimeEndpointMap<typeof artifacts>);
  const client = clientFactory({
    baseUrl: options?.baseUrl ?? artifacts.base_url,
    fetchImpl: options?.fetchImpl,
    defaultHeaders: options?.defaultHeaders,
    timeoutMs: options?.timeoutMs,
    allowInsecureHttp: options?.allowInsecureHttp,
    allowBodyOnGet: options?.allowBodyOnGet,
    idempotencyKeyFactory: options?.idempotencyKeyFactory,
    interceptors: options?.interceptors,
    websocket: options?.websocket,
    startup: options?.startup,
    retry: options?.retry
  });

  const runtimeStacks: Record<string, any> = {};
  for (const [modelId, stack] of Object.entries(artifacts.stacks)) {
    const modelKey = modelId as StackemicModelId<typeof artifacts>;
    const methodEntries: Record<string, any> = {};
    for (const [methodName, methodMeta] of Object.entries(stack.methods)) {
      const methodKey = methodName as StackemicMethodName<typeof artifacts, typeof modelKey>;
      const endpointId = (methodMeta as StackemicMethodArtifact).endpoint_id as EndpointIdForMethod<
        typeof artifacts,
        typeof modelKey,
        typeof methodKey
      >;
      const coerce = (arg: any, options?: StackemicMethodOptions) =>
        normaliseInit(methodMeta as StackemicMethodArtifact, arg, options);
      if (artifacts.endpoints[endpointId].method === 'WEBSOCKET') {
        const invokeSocket = (input: any, subscriptionOptions?: StackemicSubscriptionOptions<unknown>) => {
          const headers = Object.entries(options?.defaultHeaders ?? {});
          if (headers.some(([key, value]) => key.toLowerCase() !== 'authorization' || !/^Bearer \S+$/i.test(value))) {
            throw new Error('Browser WebSocket cannot send custom HTTP headers; only bearer Authorization is supported');
          }
          if (headers.length > 1) throw new Error('Duplicate WebSocket Authorization defaults');
          const bearer = headers.find(([key]) => key.toLowerCase() === 'authorization')?.[1].slice(7);
          return createWebSocketSubscription(
            client.url(endpointId, coerce(input)),
            artifacts.endpoints[endpointId].response_schema,
            artifacts.schemas,
            { ...options?.websocket, getToken: options?.websocket?.getToken ?? (() => bearer) },
            subscriptionOptions,
          );
        };
        invokeSocket.url = (input: any) => client.url(endpointId, coerce(input));
        methodEntries[methodName] = invokeSocket;
        continue;
      }
      const invoke = (async (
        input?: StackemicMethodInitByIds<typeof artifacts, typeof modelKey, typeof methodKey>,
        options?: StackemicMethodOptions,
      ) =>
        (client as unknown as {
          request(endpointId: PropertyKey, init?: unknown): Promise<unknown>;
        }).request(endpointId, coerce(input, options))
      ) as StackemicMethodWithTypes<
        StackemicMethodInitByIds<typeof artifacts, typeof modelKey, typeof methodKey>,
        StackemicMethodResultByIds<typeof artifacts, typeof modelKey, typeof methodKey>
      >;
      invoke.url = (input?: any, options?: StackemicMethodOptions) =>
        (client as any).url(endpointId, coerce(input, options));
      methodEntries[methodName] = invoke;
    }
    const modelMeta = (artifacts.models as Record<string, unknown>)[modelId] ?? {};
    runtimeStacks[modelId] = {
      ...(modelMeta as Record<string, unknown>),
      ...methodEntries
    };
  }

  const modelsMeta = (artifacts.models || {}) as Record<string, any>;
  const stacksMeta = (artifacts.stacks || {}) as Record<string, StackemicStackArtifact>;
  const resolveModelId = (targetRef: unknown): string | null => {
    if (typeof targetRef !== 'string' || !targetRef) return null;
    return runtimeStacks[targetRef] ? targetRef : null;
  };

  // Each stack exposes the namespaces of its primary model, limited to the
  // companion models that the stack composes.
  for (const [stackId, stackMeta] of Object.entries(stacksMeta)) {
    const namespaces = modelsMeta[stackMeta.primary_model_id]?.namespaces;
    if (!namespaces || typeof namespaces !== 'object') continue;
    const primaryStack = runtimeStacks[stackId];
    if (!primaryStack || typeof primaryStack !== 'object') continue;
    const primaryRecord = primaryStack as Record<string, any>;
    const composedModelIds = new Set(stackMeta.model_ids);

    for (const [rawAlias, targetRef] of Object.entries(namespaces as Record<string, unknown>)) {
      if (!rawAlias) continue;
      const targetModelId = resolveModelId(targetRef);
      if (!targetModelId || !composedModelIds.has(targetModelId)) continue;
      const targetStack = runtimeStacks[targetModelId];
      if (!targetStack || typeof targetStack !== 'object') continue;

      const targetMethods = stacksMeta[targetModelId]?.methods || {};
      const namespaceObject: Record<string, any> = {};
      for (const methodName of Object.keys(targetMethods)) {
        const method = (targetStack as Record<string, any>)[methodName];
        if (typeof method === 'function') {
          namespaceObject[methodName] = method;
        }
      }
      if (!Object.keys(namespaceObject).length) continue;

      const aliases = namespaceAliases(rawAlias);
      for (const alias of aliases) {
        attachIfMissing(primaryRecord, alias, namespaceObject);
      }
      for (const [methodName, method] of Object.entries(namespaceObject)) {
        for (const alias of aliases) {
          attachIfMissing(primaryRecord, `${alias}_${methodName}`, method);
        }
      }
    }
  }

  const exportedStacks: Record<string, any> = {};
  for (const [exportName, modelId] of Object.entries(artifacts.exports)) {
    exportedStacks[exportName] = runtimeStacks[modelId];
  }

  const pluginValue = createPluginValue(
    artifacts,
    client,
    pluginEntries,
  );

  const applicationBundles: Record<string, unknown> = {};
  for (const [name, application] of Object.entries(artifacts.applications)) {
    if (application.mode !== 'preserve' || !application.artifacts) continue;
    applicationBundles[name] = createStackemicClient(
      application.artifacts,
      applicationClientOptions(
        options,
        applicationBaseUrl(options?.baseUrl, application.artifacts.base_url)
      )
    );
  }

  const bundle: Record<string, any> = {
    client,
    connection: client.connection,
    stacks: runtimeStacks,
    models: artifacts.models,
    schemas: artifacts.schemas,
    apps: applicationBundles,
    plugin: pluginValue,
    ...exportedStacks,
    ...(pluginValue ?? {})
  };
  return bundle;
}
