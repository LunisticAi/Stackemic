from __future__ import annotations

import importlib

from stackemic import POST, BaseModel
from stackemic.core.schema import endpoint as endpoint_schema
from stackemic.transport import endpoint as endpoint_transport


def test_removed_bulk_decorator_is_not_a_compatibility_surface():
    try:

        class RemovedBulk(BaseModel):
            @POST("create", bulk=True)
            def create(self, name: str):
                return name
    except TypeError as exc:
        assert "bulk" in str(exc)
    else:  # pragma: no cover - regression guard
        raise AssertionError("bulk=True must not be accepted")


def test_generic_contract_helpers_have_core_ownership():
    assert callable(endpoint_schema.annotation_to_schema)
    assert callable(endpoint_schema.schema_to_type_token)
    assert callable(endpoint_transport.build_transport_contract)
    assert callable(endpoint_transport.merge_request_inputs)


def test_old_method_contract_no_longer_exports_generic_helpers():
    try:
        importlib.import_module("stackemic.core.methods.contract")
    except ModuleNotFoundError:
        return
    raise AssertionError("stackemic.core.methods compatibility package must be removed")


def test_grouped_http_input_module_is_removed():
    try:
        importlib.import_module("stackemic.core.methods.contract.http_inputs")
    except ModuleNotFoundError:
        return
    raise AssertionError("grouped HTTP input compatibility module must be removed")
