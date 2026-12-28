from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import ValidationError
from stackemic.runtime.serve.execution.payload import normalize_payload


def test_normalize_payload_rejects_unknown_fields_when_strict() -> None:
    spec = RouteSpec(id="", owner="Thing", path="/thing", http_method="POST", method_name="create")
    spec.type_info = SimpleNamespace(parameters={"name": str})
    spec.options = SimpleNamespace(strict_body=True, strict_query=False)

    def handler(self, **kwargs):
        return None

    with pytest.raises(ValidationError):
        normalize_payload({"name": "x", "extra": "y"}, set(), spec, handler)
