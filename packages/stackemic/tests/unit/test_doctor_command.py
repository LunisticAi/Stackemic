from __future__ import annotations

import pytest
import stackemic.tooling.commands.doctor as doctor_command
from stackemic.packaging.distributions import inspect_official_distributions, release_line_specifier
from stackemic.tooling.cli import main
from stackemic.tooling.parser import build_parser

RELEASE_LINE = release_line_specifier()


def test_doctor_reports_environment_checks(capsys):
    exit_code = main(["doctor"])
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Stackemic Doctor" in output
    assert "Stackemic installed" in output
    assert "SQLAlchemy installed" in output
    assert "All checks passed!" in output


def test_doctor_parser_rejects_removed_config_flag():
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["doctor", "--config", "stackemic.project.json"])


def test_doctor_distribution_inventory_reports_optional_skew(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    report = inspect_official_distributions(
        (
            type(
                "Distribution",
                (),
                {
                    "metadata": {"Name": "stackemic-fastapi"},
                    "version": "0.1.0",
                },
            )(),
        )
    )
    monkeypatch.setattr(
        doctor_command,
        "inspect_installed_distributions",
        lambda: report,
    )

    exit_code = main(["doctor", "--distributions"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert f"Official Stackemic distributions (expected {RELEASE_LINE})" in output
    assert "[FAIL] stackemic-fastapi 0.1.0 (incompatible)" in output
    assert "[MISSING] stackemic-lancedb (optional)" in output
    assert "/private/" not in output


def test_doctor_parser_accepts_distribution_inventory_flag() -> None:
    args = build_parser().parse_args(["doctor", "--distributions"])

    assert args.distributions is True
