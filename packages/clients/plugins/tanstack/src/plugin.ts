import { createTanstackHelpersFactory } from './helpers.js';
import type {
  StackemicTanstackHelpers,
} from './helpers.js';
import type {
  StackemicClientPlugin,
  StackemicClientPluginContext,
} from '@lunisticai/stackemic/sdk';
import { toRuntimeEndpointMap } from '@lunisticai/stackemic/browser';
import type {
  StackemicClientArtifacts,
  StackemicClient,
  StackemicEndpointMap,
} from '@lunisticai/stackemic/browser';

export * from './helpers.js';

export type StackemicTanstackPluginResult<
  TMap extends StackemicEndpointMap,
  TSchemas = Readonly<Record<string, unknown>>
> = {
  helpers: StackemicTanstackHelpers<TMap, TSchemas>;
  queryOptions: StackemicTanstackHelpers<TMap, TSchemas>['queryOptions'];
  mutationOptions: StackemicTanstackHelpers<TMap, TSchemas>['mutationOptions'];
  invalidate: StackemicTanstackHelpers<TMap, TSchemas>['invalidate'];
  prefetch: StackemicTanstackHelpers<TMap, TSchemas>['prefetch'];
};

type AnyArtifacts = StackemicClientArtifacts;
type AnyMap = StackemicEndpointMap;
type AnySchemas = Readonly<Record<string, unknown>>;

export const StackemicTanstack: StackemicClientPlugin<
  AnyArtifacts,
  StackemicTanstackPluginResult<AnyMap, AnySchemas>
> = {
  name: 'tanstack',
  generatedImport: {
    module: '@lunisticai/stackemic-tanstack',
    exportName: 'StackemicTanstack',
  },
  generation: {
    exports: ['helpers', 'queryOptions', 'mutationOptions', 'invalidate', 'prefetch'],
    resultType: {
      module: '@lunisticai/stackemic-tanstack',
      exportName: 'StackemicTanstackPluginResult',
      typeArguments: ['endpointMap', 'schemas'],
    },
  },
  create({ artifacts, client }: StackemicClientPluginContext<AnyArtifacts>) {
    const runtimeMap = toRuntimeEndpointMap(artifacts) as AnyMap;
    const helpers = createTanstackHelpersFactory<
      AnyMap,
      AnySchemas
    >(runtimeMap)(client as unknown as StackemicClient<AnyMap, AnySchemas>);
    return {
      helpers,
      queryOptions: helpers.queryOptions,
      mutationOptions: helpers.mutationOptions,
      invalidate: helpers.invalidate,
      prefetch: helpers.prefetch,
    };
  },
};
