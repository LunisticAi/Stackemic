import type { PeerChannel } from './channel.js';
import type { LightMember } from './member.js';
import type { StackemicClientArtifacts } from '../types.js';

/** The kind of route that a peer endpoint is, found from the endpoint ID. */
type PeerKindOf<
  A extends StackemicClientArtifacts,
  EndpointId,
> = A['peer_routes'] extends infer Routes
  ? Routes extends Readonly<
      Record<string, { readonly kind: string; readonly endpoint_id: string }>
    >
    ? {
        [Route in keyof Routes]: Routes[Route]['endpoint_id'] extends EndpointId
          ? EndpointId extends Routes[Route]['endpoint_id']
            ? Routes[Route]['kind']
            : never
          : never;
      }[keyof Routes]
    : never
  : never;

type PeerMethodMap<
  A extends StackemicClientArtifacts,
  Stack,
  StackId extends keyof A['stacks'],
> = {
  [
    Method in keyof A['stacks'][StackId]['methods'] as [
      PeerKindOf<A, A['stacks'][StackId]['methods'][Method]['endpoint_id']>,
    ] extends [never]
      ? never
      : Method
  ]: Method extends keyof Stack
    ? Stack[Method] extends (
        input?: infer Input,
        ...rest: never[]
      ) => infer Result
      ? PeerKindOf<
          A,
          A['stacks'][StackId]['methods'][Method]['endpoint_id']
        > extends 'call'
        ? (nodeId: string, input?: Input) => Promise<Awaited<Result>>
        : (nodeId: string, input?: Input) => Promise<PeerChannel>
      : never
    : never;
};

/**
 * The typed light member client: `client.<Export>.<method>(nodeId, input)` for every route that
 * the network exposes. Call routes give the result type of the HTTP method; stream and
 * WebSocket routes give a `PeerChannel`.
 */
export type StackemicPeerClient<
  A extends StackemicClientArtifacts,
  Bundle extends { readonly stacks: Readonly<Record<string, unknown>> },
> = {
  [
    Export in keyof A['exports'] as [
      keyof PeerMethodMap<
        A,
        Bundle['stacks'][A['exports'][Export] & string],
        A['exports'][Export] & keyof A['stacks']
      >,
    ] extends [never]
      ? never
      : Export
  ]: PeerMethodMap<
    A,
    Bundle['stacks'][A['exports'][Export] & string],
    A['exports'][Export] & keyof A['stacks']
  >;
};

/** The untyped client that `createPeerClient` builds from the artifacts. */
export type PeerClient = Record<
  string,
  Record<
    string,
    (nodeId: string, input?: Record<string, unknown>) => Promise<unknown>
  >
>;

/** Bind each exposed route of the artifacts to a light member. */
export function createPeerClient<
  A extends StackemicClientArtifacts,
  Bundle extends { readonly stacks: Readonly<Record<string, unknown>> } = {
    readonly stacks: Readonly<Record<string, unknown>>;
  },
>(member: LightMember, artifacts: A): StackemicPeerClient<A, Bundle> {
  const routeOf = new Map<string, { id: string; kind: string }>();
  for (const [id, route] of Object.entries(artifacts.peer_routes ?? {})) {
    routeOf.set(route.endpoint_id, { id, kind: route.kind });
  }
  const client: PeerClient = {};
  for (const [exportName, stackId] of Object.entries(artifacts.exports)) {
    const stack = artifacts.stacks[stackId];
    const bound: PeerClient[string] = {};
    for (const [method, meta] of Object.entries(stack?.methods ?? {})) {
      const route = routeOf.get((meta as { endpoint_id: string }).endpoint_id);
      if (route === undefined) continue;
      bound[method] =
        route.kind === 'call'
          ? (nodeId, input = {}) => member.call(nodeId, route.id, input)
          : (nodeId, input = {}) => member.openStream(nodeId, route.id, input);
    }
    if (Object.keys(bound).length > 0) client[exportName] = bound;
  }
  return client as unknown as StackemicPeerClient<A, Bundle>;
}
