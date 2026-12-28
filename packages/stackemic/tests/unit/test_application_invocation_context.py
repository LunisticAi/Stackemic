from __future__ import annotations

import json
import os

import pytest
from stackemic.adapters.sdk import (
    ApplicationInvocationContext,
    load_application_invocation_context,
)


def test_context_headers_are_case_insensitive_and_repr_is_secret_safe() -> None:
    context = ApplicationInvocationContext(
        headers={
            "Authorization": "Bearer top-secret",
            "X-API-Key": "also-secret",
        },
        provenance="installed-cli",
    )

    assert context.headers["AUTHORIZATION"] == "Bearer top-secret"
    assert context.headers["x-api-key"] == "also-secret"
    assert "top-secret" not in repr(context)
    assert "also-secret" not in repr(context)


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Stackemic-Runtime-Token": "control-secret"},
        {"Host": "attacker.invalid"},
        {"Content-Length": "1"},
        {"Mcp-Session-Id": "attacker-session"},
        {"Mcp-Protocol-Version": "2025-06-18"},
        {"Last-Event-ID": "attacker-event"},
        {"X-Request-ID": "use-the-dedicated-field"},
        {"bad header": "value"},
        {"x-test": "value\r\nforged: yes"},
        {"x-test": "value\x00hidden"},
        {"Authorization": "Bearer sécret"},
        {"Authorization": "one", "authorization": "two"},
        {"x-test": "x" * 8193},
    ],
)
def test_context_rejects_control_credentials_and_header_injection(headers) -> None:
    with pytest.raises(ValueError):
        ApplicationInvocationContext(headers=headers)


def test_context_rejects_non_string_or_oversized_identity_material() -> None:
    with pytest.raises(ValueError, match="strings"):
        ApplicationInvocationContext(headers={"x-user": 42})  # type: ignore[dict-item]
    with pytest.raises(ValueError, match="too many"):
        ApplicationInvocationContext(headers={f"x-header-{index}": "value" for index in range(129)})
    with pytest.raises(ValueError, match="request identifier"):
        ApplicationInvocationContext(request_id="x" * 1025)
    with pytest.raises(ValueError, match="request identifier"):
        ApplicationInvocationContext(request_id="réquest")


def test_context_payload_rejects_principal_material() -> None:
    with pytest.raises(ValueError, match="only headers and request_id"):
        ApplicationInvocationContext.from_payload(
            {
                "headers": {},
                "user": {"id": 1},
                "roles": ["admin"],
                "permissions": ["write"],
            },
            provenance="installed-cli",
        )


def test_context_file_must_be_private(tmp_path) -> None:
    path = tmp_path / "context.json"
    path.write_text(json.dumps({"headers": {}}), encoding="utf-8")
    path.chmod(0o644)

    with pytest.raises(RuntimeError, match="group or other"):
        load_application_invocation_context(
            provenance="installed-cli",
            environ={"STACKEMIC_APPLICATION_CONTEXT_FILE": str(path)},
        )


def test_context_file_must_be_regular_and_not_a_symlink(tmp_path) -> None:
    target = tmp_path / "target.json"
    target.write_text(json.dumps({"headers": {}}), encoding="utf-8")
    target.chmod(0o600)
    symlink = tmp_path / "context.json"
    symlink.symlink_to(target)

    with pytest.raises(RuntimeError, match="regular|symbolic"):
        load_application_invocation_context(
            provenance="installed-cli",
            environ={"STACKEMIC_APPLICATION_CONTEXT_FILE": str(symlink)},
        )


def test_context_can_be_read_from_inherited_descriptor() -> None:
    read_fd, write_fd = os.pipe()
    try:
        os.write(
            write_fd,
            json.dumps(
                {
                    "headers": {"authorization": "Bearer descriptor-secret"},
                    "request_id": "descriptor-request",
                }
            ).encode("utf-8"),
        )
        os.close(write_fd)
        write_fd = -1

        context = load_application_invocation_context(
            provenance="installed-mcp",
            environ={"STACKEMIC_APPLICATION_CONTEXT_FD": str(read_fd)},
        )
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)

    assert context.headers["Authorization"] == "Bearer descriptor-secret"
    assert context.request_id == "descriptor-request"
    assert context.provenance == "installed-mcp"
