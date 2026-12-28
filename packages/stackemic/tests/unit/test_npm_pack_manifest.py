from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]


def _load_tool() -> ModuleType:
    path = ROOT / "tools" / "check_npm_pack_manifest.py"
    spec = importlib.util.spec_from_file_location("check_npm_pack_manifest", path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"unable to load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_fixture(
    tmp_path: Path,
    *,
    files: list[str],
) -> tuple[Path, Path]:
    package_json = tmp_path / "package.json"
    package_json.write_text(
        json.dumps(
            {
                "name": "@lunisticai/stackemic",
                "version": "0.3.0",
                "exports": {
                    "./browser": {
                        "types": "./dist/browser.d.ts",
                        "import": "./dist/browser.js",
                    }
                },
                "bin": {"stackemic-client": "./dist/cli.js"},
            }
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "pack.json"
    manifest.write_text(
        json.dumps(
            [
                {
                    "name": "@lunisticai/stackemic",
                    "version": "0.3.0",
                    "files": [{"path": path, "size": 1} for path in files],
                }
            ]
        ),
        encoding="utf-8",
    )
    return manifest, package_json


def test_npm_pack_manifest_accepts_only_release_surface(
    tmp_path: Path,
) -> None:
    tool = _load_tool()
    manifest, package_json = _write_fixture(
        tmp_path,
        files=[
            "LICENSE",
            "README.md",
            "package.json",
            "dist/browser.d.ts",
            "dist/browser.js",
            "dist/cli.js",
        ],
    )
    report_path = tmp_path / "report.json"

    report = tool.check_pack_manifest(
        manifest,
        package_json,
        report_path=report_path,
    )

    assert report["file_count"] == 6
    assert report["required_entries"] == [
        "dist/browser.d.ts",
        "dist/browser.js",
        "dist/cli.js",
    ]
    assert json.loads(report_path.read_text(encoding="utf-8")) == report


def test_npm_pack_manifest_rejects_source_and_cache_files(tmp_path: Path) -> None:
    tool = _load_tool()
    manifest, package_json = _write_fixture(
        tmp_path,
        files=[
            "LICENSE",
            "README.md",
            "package.json",
            "dist/browser.d.ts",
            "dist/browser.js",
            "dist/cli.js",
            "src/browser.ts",
            ".env",
        ],
    )

    with pytest.raises(RuntimeError, match=r"\.env, src/browser\.ts"):
        tool.check_pack_manifest(manifest, package_json)


def test_npm_pack_manifest_requires_every_export_and_cli_file(
    tmp_path: Path,
) -> None:
    tool = _load_tool()
    manifest, package_json = _write_fixture(
        tmp_path,
        files=["LICENSE", "README.md", "package.json", "dist/browser.js"],
    )

    with pytest.raises(
        RuntimeError,
        match="dist/browser.d.ts, dist/cli.js",
    ):
        tool.check_pack_manifest(manifest, package_json)


def test_every_published_package_meets_the_release_contract() -> None:
    tool = _load_tool()
    published = {
        "@lunisticai/stackemic": "packages/clients/typescript",
        "@lunisticai/stackemic-webmcp": "packages/adapters/webmcp/client/typescript",
        "@lunisticai/stackemic-tanstack": "packages/clients/plugins/tanstack",
        "@lunisticai/stackemic-devtools": "packages/apps/devtools",
    }
    assert set(published) == set(tool.RELEASE_BINS) == set(tool.RELEASE_FOLDERS)

    for name, folder in published.items():
        package = json.loads((ROOT / folder / "package.json").read_text(encoding="utf-8"))
        assert tool.check_package_release_contract(package, name) == []


def test_only_the_typescript_client_publishes_a_wasm_folder(tmp_path: Path) -> None:
    tool = _load_tool()
    files = ["LICENSE", "README.md", "package.json", "dist/browser.d.ts", "dist/browser.js"]
    files += ["dist/cli.js", "wasm/iroh_wasm.js"]
    manifest, package_json = _write_fixture(tmp_path, files=files)
    assert "wasm/iroh_wasm.js" in tool.check_pack_manifest(manifest, package_json)["files"]

    for path in (manifest, package_json):
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text.replace("@lunisticai/stackemic", "@lunisticai/stackemic-webmcp"), "utf-8"
        )
    with pytest.raises(RuntimeError, match="wasm/iroh_wasm.js"):
        tool.check_pack_manifest(manifest, package_json)
