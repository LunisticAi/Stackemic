from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.runtime.application_service import app_registry, service


@pytest.mark.parametrize("configured_name", [None, "other.api"])
def test_installed_runtime_requires_exact_stackemic_application_identity(
    configured_name: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "runtime"
    stackemic = SimpleNamespace(app=object(), name=configured_name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service, "runtime_home", lambda _application: home)
    monkeypatch.setattr(app_registry, "resolve_app", lambda _application: stackemic)

    startup_attempt_id = str(uuid.UUID("00000000-0000-0000-0000-000000000001"))
    assert service.main(["--app", "users.api", "--startup-attempt", startup_attempt_id]) == 1

    error = json.loads((home / "startup-error.json").read_text(encoding="utf-8"))
    assert error["type"] == "ValueError"
    assert error["startup_attempt_id"] == startup_attempt_id
    assert error["message"] == (
        "Installed app entry-point identity 'users.api' must exactly match "
        "Stackemic.name; received "
        + ("no application name." if configured_name is None else "'other.api'.")
    )
