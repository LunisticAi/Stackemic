export interface StackemicMethodArtifact {
  readonly endpoint_id: string;
  readonly http_method?: string | null;
  readonly path?: string | null;
  readonly path_params: readonly string[];
  readonly query_params: readonly string[];
  readonly required_query_params?: readonly string[];
  readonly query_param_schemas?: Readonly<Record<string, unknown>>;
  readonly path_param_schemas?: Readonly<Record<string, unknown>>;
  readonly has_body?: boolean;
  readonly success_status?: string | null;
  readonly request_schema?: unknown;
  readonly request_required?: boolean;
  readonly response_schema?: unknown;
}

export interface StackemicClientSurfaceArtifact {
  readonly version: number;
  readonly [key: string]: unknown;
}

export interface StackemicStackArtifact {
  readonly export_name: string;
  readonly model_name: string;
  readonly module: string;
  readonly primary_model_id: string;
  readonly model_ids: readonly string[];
  readonly constellation_ids: readonly string[];
  readonly surface_ids: readonly string[];
  readonly endpoint_ids: readonly string[];
  readonly methods: Readonly<Record<string, StackemicMethodArtifact>>;
}

export interface StackemicApplicationArtifactV3 {
  readonly id: string;
  readonly root: string;
}

export type StackemicApplicationMode = 'merge' | 'preserve';

export interface StackemicComposedApplicationArtifactV3 {
  readonly mode: StackemicApplicationMode;
  readonly mount_path: string | null;
  readonly project_key: string;
  readonly source_project_key: string;
  readonly artifacts?: StackemicClientArtifacts;
}

/** One route that the network exposes to light members, and the artifact endpoint that types it. */
export interface StackemicPeerRouteArtifact {
  readonly kind: 'call' | 'stream' | 'websocket';
  readonly endpoint_id: string;
}

export interface StackemicClientArtifacts<
  TEndpoints extends Readonly<Record<string, StackemicEndpointArtifactV3>> =
    Readonly<Record<string, StackemicEndpointArtifactV3>>,
  TStacks extends Readonly<Record<string, StackemicStackArtifact>> = Readonly<
    Record<string, StackemicStackArtifact>
  >,
  TExports extends Readonly<Record<string, string>> = Readonly<
    Record<string, string>
  >,
  TModels = Readonly<Record<string, unknown>>,
  TSchemas = Readonly<Record<string, unknown>>,
  TApplications extends Readonly<
    Record<string, StackemicComposedApplicationArtifactV3>
  > = Readonly<Record<string, StackemicComposedApplicationArtifactV3>>,
  TClientSurfaces extends Readonly<
    Record<string, StackemicClientSurfaceArtifact>
  > = Readonly<Record<string, StackemicClientSurfaceArtifact>>,
> {
  readonly version: 3;
  readonly generated_at?: string;
  readonly application: StackemicApplicationArtifactV3;
  readonly applications: TApplications;
  readonly base_url: string;
  readonly endpoints: TEndpoints;
  readonly stacks: TStacks;
  readonly exports: TExports;
  readonly models: TModels;
  readonly schemas: TSchemas;
  readonly client_surfaces?: TClientSurfaces;
  readonly peer_routes?: Readonly<Record<string, StackemicPeerRouteArtifact>>;
}

export type StackemicStrictArtifactV3<
  TEndpoints extends Readonly<Record<string, StackemicEndpointArtifactV3>> =
    Readonly<Record<string, StackemicEndpointArtifactV3>>,
  TStacks extends Readonly<Record<string, StackemicStackArtifact>> = Readonly<
    Record<string, StackemicStackArtifact>
  >,
  TExports extends Readonly<Record<string, string>> = Readonly<
    Record<string, string>
  >,
  TModels = Readonly<Record<string, unknown>>,
  TSchemas = Readonly<Record<string, unknown>>,
  TApplications extends Readonly<
    Record<string, StackemicComposedApplicationArtifactV3>
  > = Readonly<Record<string, StackemicComposedApplicationArtifactV3>>,
  TClientSurfaces extends Readonly<
    Record<string, StackemicClientSurfaceArtifact>
  > = Readonly<Record<string, StackemicClientSurfaceArtifact>>,
> = StackemicClientArtifacts<
  TEndpoints,
  TStacks,
  TExports,
  TModels,
  TSchemas,
  TApplications,
  TClientSurfaces
>;

export interface StackemicRelatedMethodArtifact {
  readonly model_id: string;
  readonly model_name: string;
  readonly export_name: string;
  readonly method_name: string;
  readonly init_schema: unknown | null;
  readonly result_schema: unknown | null;
}

export type StackemicResponseTransport =
  'json' | 'text' | 'sse' | 'binary' | 'websocket';

export interface StackemicEndpointArtifactV3 {
  readonly id: string;
  readonly method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'WEBSOCKET';
  readonly path: string;
  readonly summary: string | null;
  readonly description: string | null;
  readonly tags: readonly string[];
  readonly path_params: readonly string[];
  readonly query_params: readonly string[];
  readonly required_query_params?: readonly string[];
  readonly query_param_schemas?: Readonly<Record<string, unknown>>;
  readonly path_param_schemas?: Readonly<Record<string, unknown>>;
  readonly request_required: boolean;
  readonly request_schema: unknown | null;
  readonly request_example?: unknown | null;
  readonly response_schema: unknown | null;
  readonly response_transport: StackemicResponseTransport;
  readonly stream_item_schema: unknown | null;
  readonly success_status: string | null;
  readonly options: {
    readonly stream?: boolean;
    readonly is_async?: boolean;
    readonly cache_ttl?: number | null;
    readonly rate_limit?: string | null;
    readonly validation?: boolean;
    readonly permissions?: readonly string[];
    readonly autostart?: readonly string[];
    readonly autostart_scope?:
      'root' | 'application' | 'tenant' | 'workspace' | 'principal';
    readonly idempotency?: {
      readonly enabled: true;
      readonly scope:
        'root' | 'application' | 'tenant' | 'workspace' | 'principal';
      readonly ttl_seconds?: number;
    };
  };
  readonly error_contract: Readonly<
    Record<string, { readonly description: string }>
  >;
  readonly related_methods: readonly StackemicRelatedMethodArtifact[];
}
