"""Official Stackemic distribution compatibility diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import metadata
from typing import Any, Iterable, Literal, cast

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from stackemic.version import __version__

DistributionState = Literal[
    "compatible",
    "incompatible",
    "missing",
    "invalid",
    "ambiguous",
    "unavailable",
]


@dataclass(frozen=True)
class OfficialDistribution:
    name: str
    required: bool


@dataclass(frozen=True)
class DistributionStatus:
    name: str
    required: bool
    state: DistributionState
    versions: tuple[str, ...] = ()


@dataclass(frozen=True)
class DistributionReport:
    expected: str
    distributions: tuple[DistributionStatus, ...]
    metadata_unavailable: bool = False

    @property
    def diagnostics(self) -> tuple[str, ...]:
        if self.metadata_unavailable:
            return ("official distribution metadata is unavailable",)
        diagnostics: list[str] = []
        for status in self.distributions:
            if status.state == "incompatible":
                diagnostics.append(
                    f"{status.name} {', '.join(status.versions)} is incompatible "
                    f"with {self.expected}"
                )
            elif status.state == "ambiguous":
                diagnostics.append(
                    f"{status.name} has multiple installed versions: {', '.join(status.versions)}"
                )
            elif status.state == "invalid":
                diagnostics.append(f"{status.name} has invalid version metadata")
            elif status.state == "missing" and status.required:
                diagnostics.append(f"{status.name} is missing")
        return tuple(diagnostics)

    @property
    def has_issues(self) -> bool:
        return bool(self.diagnostics)


class DistributionCompatibilityError(RuntimeError):
    """Raised when an active official component is outside the core release line."""


OFFICIAL_DISTRIBUTIONS = (
    OfficialDistribution("stackemic-core", required=True),
    OfficialDistribution("stackemic", required=False),
    OfficialDistribution("stackemic-audit", required=False),
    OfficialDistribution("stackemic-events", required=False),
    OfficialDistribution("stackemic-logging", required=False),
    OfficialDistribution("stackemic-middleware", required=False),
    OfficialDistribution("stackemic-ratelimit", required=False),
    OfficialDistribution("stackemic-soft-delete", required=False),
    OfficialDistribution("stackemic-timestamps", required=False),
    OfficialDistribution("stackemic-commands", required=False),
    OfficialDistribution("stackemic-files", required=False),
    OfficialDistribution("stackemic-git", required=False),
    OfficialDistribution("stackemic-projects", required=False),
    OfficialDistribution("stackemic-auth", required=False),
    OfficialDistribution("stackemic-caching", required=False),
    OfficialDistribution("stackemic-cli", required=False),
    OfficialDistribution("stackemic-fastapi", required=False),
    OfficialDistribution("stackemic-fastmcp", required=False),
    OfficialDistribution("stackemic-iroh", required=False),
    OfficialDistribution("stackemic-lancedb", required=False),
    OfficialDistribution("stackemic-lsp", required=False),
    OfficialDistribution("stackemic-mcp", required=False),
    OfficialDistribution("stackemic-sqlite-vectors", required=False),
    OfficialDistribution("stackemic-starlette", required=False),
    OfficialDistribution("stackemic-swagger", required=False),
    OfficialDistribution("stackemic-telemetry", required=False),
)
_OFFICIAL_BY_NAME = {
    canonicalize_name(distribution.name): distribution for distribution in OFFICIAL_DISTRIBUTIONS
}


def release_line_specifier(version: str = __version__) -> str:
    parsed = Version(version)
    return f">={parsed.major}.{parsed.minor},<{parsed.major}.{parsed.minor + 1}"


def inspect_official_distributions(
    distributions: Iterable[Any],
    *,
    metadata_unavailable: bool = False,
) -> DistributionReport:
    expected = release_line_specifier()
    lower_text, upper_text = expected.split(",")
    lower = Version(lower_text.removeprefix(">="))
    upper = Version(upper_text.removeprefix("<"))
    discovered: dict[str, list[str]] = {}
    if not metadata_unavailable:
        for distribution in distributions:
            distribution_metadata = getattr(distribution, "metadata", {})
            raw_name = str(distribution_metadata.get("Name", "")).strip()
            name = canonicalize_name(raw_name)
            if name not in _OFFICIAL_BY_NAME:
                continue
            discovered.setdefault(name, []).append(
                str(getattr(distribution, "version", "")).strip()
            )

    statuses: list[DistributionStatus] = []
    for definition in sorted(OFFICIAL_DISTRIBUTIONS, key=lambda value: value.name):
        versions = tuple(sorted(set(discovered.get(definition.name, ()))))
        if metadata_unavailable:
            state: DistributionState = "unavailable"
        elif not versions:
            state = "missing"
        else:
            parsed_versions: list[Version] = []
            invalid = False
            for version in versions:
                try:
                    parsed_versions.append(Version(version))
                except InvalidVersion:
                    invalid = True
                    break
            if invalid:
                state = "invalid"
            elif len(parsed_versions) > 1:
                state = "ambiguous"
            elif lower <= parsed_versions[0] < upper:
                state = "compatible"
            else:
                state = "incompatible"
        statuses.append(
            DistributionStatus(
                name=definition.name,
                required=definition.required,
                state=state,
                versions=versions,
            )
        )
    return DistributionReport(
        expected=expected,
        distributions=tuple(statuses),
        metadata_unavailable=metadata_unavailable,
    )


def inspect_installed_distributions() -> DistributionReport:
    try:
        return inspect_official_distributions(metadata.distributions())
    except Exception:
        return inspect_official_distributions((), metadata_unavailable=True)


def _status_for_name(
    name: str,
    distributions: Iterable[Any],
) -> DistributionStatus:
    canonical_name = canonicalize_name(name)
    report = inspect_official_distributions(distributions)
    return next(status for status in report.distributions if status.name == canonical_name)


def _raise_for_active_status(status: DistributionStatus) -> None:
    if status.state in {"compatible", "missing", "unavailable"}:
        return
    if status.state == "invalid":
        detail = "invalid version metadata"
    elif status.state == "ambiguous":
        detail = f"multiple installed versions {', '.join(status.versions)}"
    else:
        detail = "version " + ", ".join(status.versions)
    raise DistributionCompatibilityError(
        f"Active Stackemic distribution {status.name} has {detail}; "
        f"expected {release_line_specifier()}."
    )


def ensure_entry_point_distribution_compatible(entry_point: Any) -> None:
    distribution = getattr(entry_point, "dist", None)
    if distribution is None:
        return
    distribution_metadata = getattr(distribution, "metadata", {})
    name = canonicalize_name(str(distribution_metadata.get("Name", "")).strip())
    if name not in _OFFICIAL_BY_NAME:
        return
    _raise_for_active_status(_status_for_name(name, (distribution,)))


def _component_module_paths(component: Any) -> tuple[str, ...]:
    component_type = component if isinstance(component, type) else type(component)
    return tuple(
        str(getattr(candidate, "__module__", "")).replace(".", "/")
        for candidate in getattr(component_type, "__mro__", (component_type,))
        if str(getattr(candidate, "__module__", "")).strip()
    )


def _distribution_owns_component(distribution: Any, component: Any) -> bool:
    module_paths = _component_module_paths(component)
    files = getattr(distribution, "files", ()) or ()
    for file in files:
        file_path = str(file).replace("\\", "/").removeprefix("src/")
        for module_path in module_paths:
            if file_path == f"{module_path}.py" or file_path.startswith(f"{module_path}/"):
                return True
    return False


def _component_distribution_name(
    component: Any,
    distributions: Iterable[Any],
) -> str | None:
    for distribution in distributions:
        distribution_metadata = getattr(distribution, "metadata", {})
        name = cast(
            str,
            canonicalize_name(str(distribution_metadata.get("Name", "")).strip()),
        )
        if name not in _OFFICIAL_BY_NAME:
            continue
        if _distribution_owns_component(distribution, component):
            return name
    return None


def _matching_distributions(
    name: str,
    distributions: Iterable[Any],
) -> tuple[Any, ...]:
    canonical_name = canonicalize_name(name)
    return tuple(
        distribution
        for distribution in distributions
        if canonicalize_name(str(getattr(distribution, "metadata", {}).get("Name", "")).strip())
        == canonical_name
    )


def ensure_component_distribution_compatible(component: Any) -> None:
    try:
        installed = tuple(metadata.distributions())
    except Exception:
        return
    name = _component_distribution_name(component, installed)
    if name is None:
        return
    status = _status_for_name(name, _matching_distributions(name, installed))
    _raise_for_active_status(status)


def ensure_components_compatible(components: Iterable[Any]) -> None:
    try:
        installed = tuple(metadata.distributions())
    except Exception:
        return
    checked: set[str] = set()
    for component in components:
        name = _component_distribution_name(component, installed)
        if name is None or name in checked:
            continue
        checked.add(name)
        status = _status_for_name(name, _matching_distributions(name, installed))
        _raise_for_active_status(status)


def format_distribution_report(report: DistributionReport) -> tuple[str, ...]:
    lines = (f"Official Stackemic distributions (expected {report.expected})",)
    if report.metadata_unavailable:
        return (*lines, "[FAIL] official distribution metadata is unavailable")
    rendered = list(lines)
    for status in report.distributions:
        if status.state == "compatible":
            rendered.append(f"[OK] {status.name} {status.versions[0]}")
        elif status.state == "missing":
            requirement = "required" if status.required else "optional"
            marker = "[FAIL]" if status.required else "[MISSING]"
            rendered.append(f"{marker} {status.name} ({requirement})")
        elif status.state == "invalid":
            rendered.append(f"[FAIL] {status.name} (invalid version)")
        elif status.state == "ambiguous":
            rendered.append(f"[FAIL] {status.name} {', '.join(status.versions)} (ambiguous)")
        else:
            rendered.append(f"[FAIL] {status.name} {', '.join(status.versions)} (incompatible)")
    return tuple(rendered)


__all__ = [
    "DistributionCompatibilityError",
    "DistributionReport",
    "DistributionStatus",
    "OFFICIAL_DISTRIBUTIONS",
    "ensure_component_distribution_compatible",
    "ensure_components_compatible",
    "ensure_entry_point_distribution_compatible",
    "format_distribution_report",
    "inspect_installed_distributions",
    "inspect_official_distributions",
    "release_line_specifier",
]
