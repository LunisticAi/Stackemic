from __future__ import annotations

from typing import Any

import pytest
from stackemic import DELETE, GET, POST, PUT, STREAM, BaseModel, DownloadFile, Stack
from stackemic.core.stacks.config_builder import build_stack_config


def _routes(stack: type[Any]) -> dict[str, Any]:
    return {route.method_name: route for route in build_stack_config(stack).routes}


def test_route_spec_derives_returns_file_from_the_return_annotation() -> None:
    class Files(Stack(BaseModel)):
        __tablename__ = "download_route_spec_files"

        @GET("clip")
        def clip(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="clip.mp4")

        @POST("export")
        def export(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="export.csv")

        @GET("data")
        def data(self) -> dict[str, int]:
            return {"value": 1}

    routes = _routes(Files)

    assert routes["clip"].returns_file is True
    assert routes["export"].returns_file is True
    assert routes["data"].returns_file is False


@pytest.mark.parametrize("verb", [PUT, DELETE])
def test_file_routes_require_get_or_post(verb: Any) -> None:
    class Files(Stack(BaseModel)):
        __tablename__ = "download_route_spec_methods"

        @verb("clip")
        def clip(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="clip.mp4")

    with pytest.raises(TypeError, match="DownloadFile.*GET or POST"):
        build_stack_config(Files)


def test_file_routes_reject_stream() -> None:
    class Files(Stack(BaseModel)):
        __tablename__ = "download_route_spec_stream"

        @STREAM
        @GET("clip")
        def clip(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="clip.mp4")

    with pytest.raises(TypeError, match="DownloadFile.*@STREAM"):
        build_stack_config(Files)


def test_file_routes_reject_response_cache() -> None:
    class Files(Stack(BaseModel)):
        __tablename__ = "download_route_spec_cache"

        @GET("clip", cache_ttl=60)
        def clip(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="clip.mp4")

    with pytest.raises(ValueError, match="DownloadFile.*cache_ttl"):
        build_stack_config(Files)


def test_file_routes_reject_idempotency() -> None:
    class Files(Stack(BaseModel)):
        __tablename__ = "download_route_spec_idempotency"

        @POST("clip", policies={"idempotency": {"enabled": True}})
        def clip(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="clip.mp4")

    with pytest.raises(ValueError, match="DownloadFile.*idempotency"):
        build_stack_config(Files)


@pytest.mark.parametrize("status", [204, 302, 404])
def test_file_routes_require_a_success_status_with_a_body(status: int) -> None:
    class Files(Stack(BaseModel)):
        __tablename__ = "download_route_spec_status"

        @GET("clip", response_status=status)
        def clip(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="clip.mp4")

    with pytest.raises(ValueError, match="DownloadFile.*response_status"):
        build_stack_config(Files)
