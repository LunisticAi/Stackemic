from __future__ import annotations

import re
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from stackemic import BaseModel, Orbit, Stack, Stackemic, __version__
from stackemic.packaging.distributions import (
    DistributionCompatibilityError,
    inspect_official_distributions,
    release_line_specifier,
)

RELEASE_LINE = release_line_specifier()
MINOR = __version__.rpartition(".")[0]


@dataclass(frozen=True)
class _Distribution:
    name: str
    version: str
    files: tuple[str, ...] = ()

    @property
    def metadata(self) -> dict[str, str]:
        return {"Name": self.name}


def _status_map(report):
    return {status.name: status for status in report.distributions}


def test_distribution_inventory_is_curated_sorted_and_release_line_aware() -> None:
    report = inspect_official_distributions(
        (
            _Distribution("unrelated", "99.0"),
            _Distribution("Stackemic_FastAPI", f"{MINOR}.9"),
            _Distribution("stackemic-core", f"{__version__}+local"),
            _Distribution("stackemic-cli", "0.1.7"),
        )
    )
    statuses = _status_map(report)

    assert release_line_specifier("0.3.9") == ">=0.3,<0.4"
    assert [status.name for status in report.distributions] == sorted(statuses)
    assert "unrelated" not in statuses
    assert statuses["stackemic-core"].state == "compatible"
    assert statuses["stackemic-fastapi"].state == "compatible"
    assert statuses["stackemic-cli"].state == "incompatible"
    assert statuses["stackemic-lancedb"].state == "missing"
    assert statuses["stackemic-lancedb"].required is False
    assert report.has_issues is True


def test_distribution_inventory_collapses_equal_duplicates_and_rejects_skew() -> None:
    report = inspect_official_distributions(
        (
            _Distribution("stackemic-core", __version__),
            _Distribution("Stackemic-Core", __version__),
            _Distribution("stackemic-auth", f"{MINOR}.1"),
            _Distribution("stackemic-auth", f"{MINOR}.2"),
        )
    )
    statuses = _status_map(report)

    assert statuses["stackemic-core"].state == "compatible"
    assert statuses["stackemic-core"].versions == (__version__,)
    assert statuses["stackemic-auth"].state == "ambiguous"
    assert statuses["stackemic-auth"].versions == (f"{MINOR}.1", f"{MINOR}.2")


def test_distribution_inventory_reports_invalid_versions_without_paths() -> None:
    report = inspect_official_distributions(
        (_Distribution("stackemic-fastmcp", "/private/build/path"),)
    )
    status = _status_map(report)["stackemic-fastmcp"]

    assert status.state == "invalid"
    assert status.versions == ("/private/build/path",)
    assert "/private/build/path" not in "\n".join(report.diagnostics)


@pytest.mark.parametrize("scope", ("app", "orbit", "stack"))
def test_active_incompatible_plugin_fails_before_build(
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
) -> None:
    import stackemic.packaging.distributions as distributions

    class Plugin:
        name = "incompatible"

        def build(self, _ctx):
            raise AssertionError("plugin build must not run")

    Plugin.__module__ = "stackemic.plugins.auth"
    plugin = Plugin()
    monkeypatch.setattr(
        distributions.metadata,
        "distributions",
        lambda **_kwargs: iter(
            (
                _Distribution(
                    "stackemic-auth",
                    "0.1.0",
                    ("stackemic/plugins/auth/plugin.py",),
                ),
            )
        ),
    )

    kwargs: dict[str, object] = {"stacks": []}
    if scope == "app":
        kwargs["plugins"] = [plugin]
    elif scope == "orbit":
        kwargs["orbits"] = [Orbit(slug="plugin", plugins=(plugin,))]
    else:

        class Item(BaseModel):
            id: int

        kwargs["stacks"] = [Stack(Item, plugins=[plugin])]

    with pytest.raises(
        DistributionCompatibilityError,
        match=r"stackemic-auth has version 0\.1\.0.*" + re.escape(RELEASE_LINE),
    ):
        Stackemic("incompatible-plugin", **kwargs)


def test_metadata_provider_failure_is_deterministic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import stackemic.packaging.distributions as distributions

    def fail(**_kwargs):
        raise RuntimeError("/private/provider/path")

    monkeypatch.setattr(distributions.metadata, "distributions", fail)

    report = distributions.inspect_installed_distributions()

    assert report.has_issues is True
    assert report.diagnostics == ("official distribution metadata is unavailable",)
    assert "/private/provider/path" not in "\n".join(report.diagnostics)


def test_missing_entry_point_distribution_metadata_is_not_invented() -> None:
    import stackemic.packaging.distributions as distributions

    entry_point = SimpleNamespace(name="custom")

    distributions.ensure_entry_point_distribution_compatible(entry_point)
