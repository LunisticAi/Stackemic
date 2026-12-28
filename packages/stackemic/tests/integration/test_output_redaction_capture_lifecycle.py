from __future__ import annotations

import sys
from typing import Any

import pytest
from _pytest.capture import CaptureIO
from stackemic import GET, BaseModel, Stack
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app

_CAPTURE_TO_CLOSE: CaptureIO | None = None
_NEXT_CAPTURE: CaptureIO | None = None


class OutputCaptureLifecycleSurface(Stack(BaseModel)):
    __tablename__ = "output_capture_lifecycle_surfaces"

    @GET("close-capture")
    def close_capture(self) -> dict[str, bool]:
        assert _CAPTURE_TO_CLOSE is not None
        assert _NEXT_CAPTURE is not None
        sys.stdout = _NEXT_CAPTURE
        _CAPTURE_TO_CLOSE.close()
        return {"ok": True}


@pytest.mark.integration
def test_http_request_survives_pytest_capture_stream_replacement() -> None:
    global _CAPTURE_TO_CLOSE, _NEXT_CAPTURE

    original_stdout: Any = sys.stdout
    stale_capture = CaptureIO()
    live_capture = CaptureIO()
    _CAPTURE_TO_CLOSE = stale_capture
    _NEXT_CAPTURE = live_capture
    sys.stdout = stale_capture
    try:
        runtime = make_public_app(
            "output-capture-lifecycle",
            stacks=[OutputCaptureLifecycleSurface],
        )
        with TestClient(runtime.app) as client:
            response = client.get("/output_capture_lifecycle_surfaces/close-capture")
    finally:
        sys.stdout = original_stdout
        _CAPTURE_TO_CLOSE = None
        _NEXT_CAPTURE = None
        live_capture.close()

    assert response.status_code == 200
    assert response.json() == {"ok": True}
