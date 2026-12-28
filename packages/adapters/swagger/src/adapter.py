"""Swagger adapter entrypoint."""

from __future__ import annotations

from stackemic.adapters.sdk import (
    NO_ADAPTER_REFRESH,
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    AdapterMount,
    FactoryRefreshChange,
    PreparedAdapterRefresh,
)

from .config import SwaggerAdapterConfig
from .documentation import create_documentation, public_target_base_url
from .runtime import build_swagger_runtime


class SwaggerAdapter(Adapter):
    """Documentation-only adapter that mounts the Swagger dashboard."""

    name = "swagger"
    output_kind = "mount"

    def __init__(
        self,
        mount_path: str = "/_stackemic/swagger",
        target_base_url: str | None = None,
        title: str | None = None,
    ) -> None:
        self.config = SwaggerAdapterConfig(
            mount_path=mount_path,
            target_base_url=target_base_url,
            title=title,
        )

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        app = build_swagger_runtime(ctx, self.config)
        return AdapterBuildResult(
            target=app,
            documentation=create_documentation(ctx, self.config),
            mounts=(AdapterMount(path=self.config.mount_path, app=app),),
            metadata={
                "mount_path": self.config.mount_path,
                "openapi_path": f"{self.config.mount_path.rstrip('/')}/openapi.json",
                "target_base_url": public_target_base_url(self.config.target_base_url),
                "title": self.config.title or f"{ctx.app_name} API",
            },
        )

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        del ctx, change
        return NO_ADAPTER_REFRESH
