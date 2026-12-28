from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from stackemic.tooling import freeze
from stackemic.tooling.commands.report import handle_report
from stackemic.tooling.parser import build_parser


def test_freeze_helpers_do_not_expose_runtime_mode_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("STACKEMIC_FREEZE_PATH", raising=False)

    assert not hasattr(freeze, "is_frozen_mode")
    with pytest.raises(RuntimeError, match="Freeze artifact path"):
        freeze.load_freeze()


def test_report_uses_canonical_runtime_mode_and_omits_inert_flags(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("STACKEMIC_MODE", "prod")
    monkeypatch.setenv("STACKEMIC_FREEZE_PATH", "ignored.json")
    monkeypatch.setenv("STACKEMIC_STRICT_ENUMS", "1")

    assert handle_report(SimpleNamespace()) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "prod"
    assert "freeze_path" not in report
    assert "strict_enums" not in report
    assert "strict_mapping" not in report
    assert "sqlite_pragma_fk" not in report


def test_freeze_cli_is_described_as_offline_tooling() -> None:
    parser = build_parser()

    freeze_help = parser._subparsers._group_actions[0].choices["freeze"].description or ""
    assert "offline" in freeze_help.lower()
