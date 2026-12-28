import type { StackemicClientArtifacts } from '../types.js';
import type {
  StackemicClient as StackemicTypedClient,
  StackemicEndpointMap,
  StackemicEndpointSpec,
  StackemicClientOptions,
} from '../runtime.js';
import type { PluginGeneration } from './generation.js';

export type StackemicRuntimeEndpointMap<TArtifacts extends StackemicClientArtifacts> = {
  [EndpointId in keyof TArtifacts['endpoints']]: StackemicEndpointSpec & {
    id: TArtifacts['endpoints'][EndpointId]['id'];
    method: TArtifacts['endpoints'][EndpointId]['method'];
    path: TArtifacts['endpoints'][EndpointId]['path'];
    pathParams: TArtifacts['endpoints'][EndpointId]['path_params'];
    queryParams: TArtifacts['endpoints'][EndpointId]['query_params'];
    queryParamSchemas: TArtifacts['endpoints'][EndpointId]['query_param_schemas'];
    hasBody: TArtifacts['endpoints'][EndpointId]['request_required'] extends true
      ? true
      : TArtifacts['endpoints'][EndpointId]['request_schema'] extends null
        ? false
        : true;
    successStatus: TArtifacts['endpoints'][EndpointId]['success_status'];
    requestSchema: TArtifacts['endpoints'][EndpointId]['request_schema'];
    responseSchema: TArtifacts['endpoints'][EndpointId]['response_schema'];
    responseTransport: TArtifacts['endpoints'][EndpointId]['response_transport'];
    streamItemSchema: TArtifacts['endpoints'][EndpointId]['stream_item_schema'];
    requestRequired: TArtifacts['endpoints'][EndpointId]['request_required'];
  };
};

export interface StackemicClientPluginContext<
  TArtifacts extends StackemicClientArtifacts,
  TMap extends StackemicEndpointMap = StackemicRuntimeEndpointMap<TArtifacts>
> {
  artifacts: TArtifacts;
  client: StackemicTypedClient<TMap, TArtifacts['schemas']>;
}

export interface StackemicClientPlugin<
  TArtifacts extends StackemicClientArtifacts = StackemicClientArtifacts,
  TPlugin = unknown
> {
  name: string;
  generatedImport?: {
    module: string;
    exportName: string;
    arguments?: readonly unknown[];
  };
  generation?: PluginGeneration;
  validateArtifacts?: (artifacts: TArtifacts) => void;
  create(
    context: StackemicClientPluginContext<TArtifacts, StackemicRuntimeEndpointMap<TArtifacts>>
  ): TPlugin | undefined;
}

export type StackemicClientPluginInput<
  TArtifacts extends StackemicClientArtifacts,
  TPlugin = unknown
> = StackemicClientPlugin<TArtifacts, TPlugin>;

type StackemicClientPluginInputConstraint = {
  name: string;
  create: (...args: never[]) => unknown;
};

export interface StackemicClientOptionsWithPlugins<
  TArtifacts extends StackemicClientArtifacts,
  TPlugins extends readonly StackemicClientPluginInputConstraint[] = readonly StackemicClientPlugin[]
> extends StackemicClientOptions {
  plugins?: TPlugins;
}
