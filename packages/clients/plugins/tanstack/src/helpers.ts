import type {
  QueryClient,
  UseMutationOptions,
  UseQueryOptions
} from '@tanstack/react-query';

import type {
  StackemicClient,
  StackemicEndpointResult,
  StackemicEndpointMap,
  StackemicRequestInitFor,
} from '@stackemic/typescript/browser';

type PathParamsFor<T extends readonly string[]> = T[number] extends never
  ? Record<string, never>
  : { [K in T[number]]: string | number };

type PathParamsField<T extends readonly string[]> = T[number] extends never
  ? { pathParams?: undefined }
  : { pathParams: PathParamsFor<T> };

export type StackemicQueryKey<
  TMap extends StackemicEndpointMap,
  TId extends keyof TMap
> = readonly [
  'stackemic',
  TId,
  PathParamsField<TMap[TId]['pathParams']> extends { pathParams: infer TPath }
    ? TPath
    : null,
  NonNullable<StackemicRequestInitFor<TMap, TId>['query']> | null
];

export interface StackemicMutationVariables<
  TMap extends StackemicEndpointMap,
  TId extends keyof TMap
> {
  init?: StackemicRequestInitFor<TMap, TId>;
}

export interface StackemicTanstackHelpers<
  TMap extends StackemicEndpointMap,
  TSchemas = Readonly<Record<string, unknown>>
> {
  queryKey<TId extends keyof TMap>(
    id: TId,
    init?: StackemicRequestInitFor<TMap, TId>
  ): StackemicQueryKey<TMap, TId>;
  queryOptions<TId extends keyof TMap, TError = Error>(
    id: TId,
    init?: StackemicRequestInitFor<TMap, TId>
  ): UseQueryOptions<
    StackemicEndpointResult<TMap, TId, TSchemas>,
    TError,
    StackemicEndpointResult<TMap, TId, TSchemas>,
    StackemicQueryKey<TMap, TId>
  >;
  mutationOptions<TId extends keyof TMap, TError = Error>(
    id: TId
  ): UseMutationOptions<
    StackemicEndpointResult<TMap, TId, TSchemas>,
    TError,
    StackemicMutationVariables<TMap, TId>,
    unknown
  >;
  invalidate<TId extends keyof TMap>(
    queryClient: QueryClient,
    id: TId,
    init?: StackemicRequestInitFor<TMap, TId>
  ): Promise<void>;
  prefetch<TId extends keyof TMap>(
    queryClient: QueryClient,
    id: TId,
    init?: StackemicRequestInitFor<TMap, TId>
  ): Promise<void>;
}

export function createTanstackHelpersFactory<
  TMap extends StackemicEndpointMap,
  TSchemas = Readonly<Record<string, unknown>>
>(
  map: TMap
) {
  return function createTanstackHelpers(
    client: StackemicClient<TMap, TSchemas>
  ): StackemicTanstackHelpers<TMap, TSchemas> {
    function queryKey<TId extends keyof TMap>(
      id: TId,
      init?: StackemicRequestInitFor<TMap, TId>
    ): StackemicQueryKey<TMap, TId> {
      const pathParams = (init as { pathParams?: unknown })?.pathParams ?? null;
      const query = init?.query ?? null;
      return ['stackemic', id, pathParams as never, query as never];
    }

    function queryOptions<TId extends keyof TMap, TError = Error>(
      id: TId,
      init?: StackemicRequestInitFor<TMap, TId>
    ): UseQueryOptions<
      StackemicEndpointResult<TMap, TId, TSchemas>,
      TError,
      StackemicEndpointResult<TMap, TId, TSchemas>,
      StackemicQueryKey<TMap, TId>
    > {
      const execute = (
        client as unknown as {
          request(endpointId: PropertyKey, requestInit?: unknown): Promise<unknown>;
        }
      ).request;
      return {
        queryKey: queryKey(id, init) as StackemicQueryKey<TMap, TId>,
        queryFn: () =>
          execute(id, init) as Promise<StackemicEndpointResult<TMap, TId, TSchemas>>
      } as UseQueryOptions<
        StackemicEndpointResult<TMap, TId, TSchemas>,
        TError,
        StackemicEndpointResult<TMap, TId, TSchemas>,
        StackemicQueryKey<TMap, TId>
      >;
    }

    function mutationOptions<TId extends keyof TMap, TError = Error>(
      id: TId
    ): UseMutationOptions<
      StackemicEndpointResult<TMap, TId, TSchemas>,
      TError,
      StackemicMutationVariables<TMap, TId>,
      unknown
    > {
      const execute = (
        client as unknown as {
          request(endpointId: PropertyKey, requestInit?: unknown): Promise<unknown>;
        }
      ).request;
      return {
        mutationFn: (variables) =>
          execute(id, variables?.init) as Promise<StackemicEndpointResult<TMap, TId, TSchemas>>
      } as UseMutationOptions<
        StackemicEndpointResult<TMap, TId, TSchemas>,
        TError,
        StackemicMutationVariables<TMap, TId>,
        unknown
      >;
    }

    async function invalidate<TId extends keyof TMap>(
      queryClient: QueryClient,
      id: TId,
      init?: StackemicRequestInitFor<TMap, TId>
    ): Promise<void> {
      await queryClient.invalidateQueries({ queryKey: queryKey(id, init) as never });
    }

    async function prefetch<TId extends keyof TMap>(
      queryClient: QueryClient,
      id: TId,
      init?: StackemicRequestInitFor<TMap, TId>
    ): Promise<void> {
      const opts = queryOptions(id, init);
      await queryClient.prefetchQuery(opts as any);
    }

    return {
      queryKey,
      queryOptions,
      mutationOptions,
      invalidate,
      prefetch,
    } as StackemicTanstackHelpers<TMap, TSchemas>;
  };
}
