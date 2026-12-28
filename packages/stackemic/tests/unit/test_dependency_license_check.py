from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]


def _load_tool() -> ModuleType:
    path = ROOT / "tools" / "check_dependency_licenses.py"
    spec = importlib.util.spec_from_file_location("check_dependency_licenses", path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"unable to load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _write_policy_files(
    tmp_path: Path,
    *,
    overrides: dict[str, object] | None = None,
    exceptions: dict[str, object] | None = None,
) -> tuple[Path, Path, Path]:
    allowlist = tmp_path / "allowlist.txt"
    allowlist.write_text(
        "\n".join(
            [
                "Apache-2.0",
                "BSD-2-Clause",
                "BSD-3-Clause",
                "LicenseRef-Docutils-Public-Domain",
                "LicenseRef-PyPI-BSD",
                "MIT",
                "0BSD",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    override_path = _write_json(
        tmp_path / "overrides.json",
        overrides or {},
    )
    exception_path = _write_json(
        tmp_path / "copyleft-exceptions.json",
        exceptions or {},
    )
    return allowlist, override_path, exception_path


def test_expression_tokens_enforce_license_references() -> None:
    tool = _load_tool()

    assert tool._expression_tokens(
        "MIT OR LicenseRef-Proprietary WITH Classpath-exception-2.0"
    ) == {
        "MIT",
        "LicenseRef-Proprietary",
        "Classpath-exception-2.0",
    }


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "License :: OSI Approved :: Apache Software License",
            {"Apache-2.0"},
        ),
        (
            "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)",
            {"MPL-2.0"},
        ),
        (
            "License :: OSI Approved :: BSD License",
            {"LicenseRef-PyPI-BSD"},
        ),
        ("Acme Permissive License", {"Acme Permissive License"}),
    ],
)
def test_cyclonedx_license_names_are_mapped_without_word_tokenization(
    name: str,
    expected: set[str],
) -> None:
    tool = _load_tool()

    assert (
        tool._cyclonedx_component_licenses({"licenses": [{"license": {"name": name}}]}) == expected
    )


def test_spdx_iterator_skips_only_the_document_root() -> None:
    tool = _load_tool()
    document = {
        "name": "@lunisticai/stackemic-devtools@0.3.0",
        "documentDescribes": ["SPDXRef-root"],
        "packages": [
            {
                "SPDXID": "SPDXRef-root",
                "name": "@lunisticai/stackemic-devtools",
                "versionInfo": "0.3.0",
                "licenseDeclared": "NOASSERTION",
            },
            {
                "SPDXID": "SPDXRef-client",
                "name": "@lunisticai/stackemic",
                "versionInfo": "0.3.0",
                "licenseDeclared": "MPL-2.0",
                "externalRefs": [
                    {
                        "referenceCategory": "PACKAGE-MANAGER",
                        "referenceType": "purl",
                        "referenceLocator": ("pkg:npm/%40lunisticai/stackemic@0.3.0"),
                    }
                ],
            },
        ],
    }

    assert tool._iter_spdx_packages(document) == [
        (
            "@lunisticai/stackemic",
            "0.3.0",
            "pkg:npm/%40lunisticai/stackemic@0.3.0",
            {"MPL-2.0"},
        )
    ]


def test_exact_version_override_repairs_missing_sbom_metadata(
    tmp_path: Path,
) -> None:
    tool = _load_tool()
    allowlist, overrides, exceptions = _write_policy_files(
        tmp_path,
        overrides={
            "pkg:pypi/caio@0.9.25": {
                "licenses": ["Apache-2.0"],
                "evidence": (
                    "https://github.com/mosquito/caio/blob/"
                    "bf8da967679914a8879501db386168bd8e3ece76/COPYING"
                ),
            }
        },
    )
    sbom = _write_json(
        tmp_path / "sbom.json",
        {
            "components": [
                {
                    "name": "caio",
                    "version": "0.9.25",
                    "purl": "pkg:pypi/caio@0.9.25",
                }
            ]
        },
    )

    assert (
        tool.main(
            [
                "check_dependency_licenses.py",
                str(allowlist),
                str(overrides),
                str(exceptions),
                str(sbom),
            ]
        )
        == 0
    )


def test_version_mismatch_does_not_apply_override_and_reports_it_stale(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tool = _load_tool()
    allowlist, overrides, exceptions = _write_policy_files(
        tmp_path,
        overrides={
            "pkg:pypi/caio@0.9.25": {
                "licenses": ["Apache-2.0"],
                "evidence": "https://pypi.org/project/caio/0.9.25/",
            }
        },
    )
    sbom = _write_json(
        tmp_path / "sbom.json",
        {
            "components": [
                {
                    "name": "caio",
                    "version": "0.9.26",
                    "purl": "pkg:pypi/caio@0.9.26",
                }
            ]
        },
    )

    assert (
        tool.main(
            [
                "check_dependency_licenses.py",
                str(allowlist),
                str(overrides),
                str(exceptions),
                str(sbom),
            ]
        )
        == 1
    )
    stderr = capsys.readouterr().err
    assert "caio@0.9.26: missing license metadata" in stderr
    assert "unused or stale license override: pkg:pypi/caio@0.9.25" in stderr


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {
                "pkg:pypi/caio@0.9.25": {
                    "licenses": [],
                    "evidence": "https://pypi.org/project/caio/0.9.25/",
                }
            },
            "must contain a non-empty licenses list",
        ),
        (
            {
                "pkg:pypi/caio@0.9.25": {
                    "licenses": ["Apache-2.0"],
                    "evidence": "http://example.com/caio/0.9.25/",
                }
            },
            "must use an HTTPS evidence URL",
        ),
        (
            {
                "caio@0.9.25": {
                    "licenses": ["Apache-2.0"],
                    "evidence": "https://example.com/caio/0.9.25/",
                }
            },
            "key must be an exact versioned purl",
        ),
    ],
)
def test_override_schema_is_strict(
    tmp_path: Path,
    overrides: dict[str, object],
    message: str,
) -> None:
    tool = _load_tool()
    path = _write_json(tmp_path / "overrides.json", overrides)

    with pytest.raises(ValueError, match=message):
        tool._load_overrides(path)


def test_runtime_sbom_rejects_unreviewed_copyleft(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tool = _load_tool()
    allowlist, overrides, exceptions = _write_policy_files(tmp_path)
    sbom = _write_json(
        tmp_path / "sbom-runtime.json",
        {
            "components": [
                {
                    "name": "future-runtime",
                    "version": "1.0.0",
                    "purl": "pkg:pypi/future-runtime@1.0.0",
                    "licenses": [{"license": {"id": "GPL-3.0-or-later"}}],
                }
            ]
        },
    )

    assert (
        tool.main(
            [
                "check_dependency_licenses.py",
                str(allowlist),
                str(overrides),
                str(exceptions),
                str(sbom),
            ]
        )
        == 1
    )
    assert "future-runtime@1.0.0: disallowed licenses GPL-3.0-or-later" in capsys.readouterr().err


def test_exact_non_distributed_tooling_exception_allows_named_package(tmp_path: Path) -> None:
    tool = _load_tool()
    allowlist, overrides, exceptions = _write_policy_files(
        tmp_path,
        exceptions={
            "pkg:pypi/docutils@0.22.4": {
                "licenses": ["GPL-3.0-or-later"],
                "usage": "non-distributed-tooling",
                "evidence": "https://example.com/legal/docutils-0.22.4",
            }
        },
    )
    sbom = _write_json(
        tmp_path / "sbom-tooling.json",
        {
            "components": [
                {
                    "name": "docutils",
                    "version": "0.22.4",
                    "purl": "pkg:pypi/docutils@0.22.4",
                    "licenses": [{"license": {"id": "GPL-3.0-or-later"}}],
                }
            ]
        },
    )

    assert (
        tool.main(
            [
                "check_dependency_licenses.py",
                str(allowlist),
                str(overrides),
                str(exceptions),
                str(sbom),
            ]
        )
        == 0
    )


def test_copyleft_exception_schema_requires_exact_tooling_scope(tmp_path: Path) -> None:
    tool = _load_tool()
    path = _write_json(
        tmp_path / "exceptions.json",
        {
            "pkg:pypi/docutils@0.22.4": {
                "licenses": ["GPL-3.0-or-later"],
                "usage": "runtime",
                "evidence": "https://example.com/legal/docutils-0.22.4",
            }
        },
    )

    with pytest.raises(ValueError, match="usage must be non-distributed-tooling"):
        tool._load_copyleft_exceptions(path)


def test_cli_requires_allowlist_overrides_and_at_least_one_sbom(
    capsys: pytest.CaptureFixture[str],
) -> None:
    tool = _load_tool()

    assert tool.main(["check_dependency_licenses.py", "allowlist", "overrides", "sbom"]) == 2
    assert (
        "<allowlist> <overrides> <copyleft-exceptions> <sbom> [<sbom> ...]"
        in capsys.readouterr().err
    )
