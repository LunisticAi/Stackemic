"""Subprocess worker for loading metadata from a project symbol."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import traceback
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    package_root = Path(__file__).resolve().parents[3]
    if str(package_root) not in sys.path:
        sys.path.insert(0, str(package_root))

from stackemic.runtime.codegen.catalog.cache import load_project_meta_by_key


def _read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {}


def _read_artifact_from_entry(entry: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return {}
    payload_path = entry.get("path")
    if not isinstance(payload_path, str):
        return {}
    payload = _read_json(Path(payload_path))
    if isinstance(payload, dict):
        return payload
    return {}


def _collect_artifacts(
    project_root: Path,
    project_key: str,
    artifacts_path: Path | None,
) -> dict[str, dict[str, Any]]:
    if artifacts_path is not None:
        if not artifacts_path.is_dir():
            return {}
        root_artifacts = _read_json(artifacts_path / "stackemic.artifacts.json")
        if isinstance(root_artifacts, dict):
            return {
                k: root_artifacts.get(k, {}) if isinstance(root_artifacts.get(k, {}), dict) else {}
                for k in [
                    "router",
                    "models",
                    "openapi",
                    "stacks",
                    "runtime_topology",
                    "client",
                    "devtools_view",
                ]
            }

    cache_meta = load_project_meta_by_key(
        project_key,
        source="runtime",
        project_root=project_root,
    )
    meta_artifacts = cache_meta.get("artifacts")
    if not isinstance(meta_artifacts, dict):
        return {}
    return {
        "router": _read_artifact_from_entry(meta_artifacts.get("router", {})),
        "models": _read_artifact_from_entry(meta_artifacts.get("models", {})),
        "openapi": _read_artifact_from_entry(meta_artifacts.get("openapi", {})),
        "stacks": _read_artifact_from_entry(meta_artifacts.get("stacks", {})),
        "runtime_topology": _read_artifact_from_entry(meta_artifacts.get("runtime_topology", {})),
        "client": _read_artifact_from_entry(meta_artifacts.get("client", {})),
        "devtools_view": _read_artifact_from_entry(meta_artifacts.get("devtools_view", {})),
    }


def _extract_symbol(
    module_obj: Any,
    symbol_name: str,
) -> tuple[Any, str, str | None]:
    try:
        return getattr(module_obj, symbol_name), "ok", None
    except AttributeError:
        return None, "failed", "STACKEMIC_METADATA_SYMBOL_MISSING"


def _extract_config(value: Any) -> tuple[Any, str, str | None]:
    for attr in ("config", "get_config"):
        if hasattr(value, attr):
            raw = getattr(value, attr)
            if callable(raw):
                value = raw()
            else:
                value = raw
            if hasattr(value, "to_dict"):
                return value.to_dict(), "ok", None
            if isinstance(value, dict):
                return value, "ok", None
            return None, "failed", "STACKEMIC_METADATA_CONFIG_INVALID"
    return None, "failed", "STACKEMIC_METADATA_SYMBOL_MISSING"


def _extract_application(value: Any) -> tuple[dict[str, str] | None, str | None]:
    runtime_ref = getattr(value, "runtime_project_ref", None)
    application_id = str(getattr(runtime_ref, "key", "") or "").strip()
    application_root_raw = getattr(runtime_ref, "project_root", None)
    if not application_id or application_root_raw is None:
        return None, "STACKEMIC_METADATA_APPLICATION_IDENTITY_INVALID"
    application_root = Path(application_root_raw).expanduser().resolve()
    return {
        "id": application_id,
        "root": str(application_root),
    }, None


def _load_config_and_artifacts(
    module: str,
    symbol: str,
    project_root: Path,
    artifacts_path: Path | None,
) -> dict[str, Any]:
    module_obj = importlib.import_module(module)
    value, status, code = _extract_symbol(module_obj, symbol)
    if status != "ok":
        return {
            "status": "failed",
            "code": code,
            "error": f"metadata symbol '{symbol}' is missing",
        }
    config_payload, status, code = _extract_config(value)
    if status != "ok":
        return {
            "status": "failed",
            "code": code,
            "error": f"metadata symbol '{symbol}' is missing or invalid",
        }
    config_dict = _as_dict(config_payload)

    application, application_error = _extract_application(value)
    if application is None:
        return {
            "status": "failed",
            "code": application_error,
            "error": (
                f"metadata symbol '{symbol}' does not expose canonical runtime application identity"
            ),
        }
    return {
        "status": "ok",
        "application": application,
        "config": config_dict,
        "artifacts": _collect_artifacts(
            project_root,
            application["id"],
            artifacts_path,
        ),
    }


def _failure_location(exc: BaseException, project_root: Path) -> list[object] | None:
    """The deepest file and line inside the project that raised `exc`."""

    def inside(filename: str | None) -> bool:
        if not filename:
            return False
        path = Path(filename).resolve()
        return project_root in path.parents and ".venv" not in path.parts

    if isinstance(exc, SyntaxError) and inside(exc.filename) and exc.lineno:
        return [str(Path(str(exc.filename)).resolve()), exc.lineno]
    for frame in reversed(traceback.extract_tb(exc.__traceback__)):
        if inside(frame.filename) and frame.lineno:
            return [str(Path(frame.filename).resolve()), frame.lineno]
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--module", required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--import-path", action="append", default=[])
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--artifacts-path", required=False)
    args = parser.parse_args()

    project_root = Path(args.project_root).expanduser().resolve()
    if not project_root.exists():
        print(json.dumps({"status": "failed", "error": "project root does not exist"}))
        return 0

    import_paths = [str(Path(path).expanduser().resolve()) for path in args.import_path]
    if str(project_root) not in import_paths:
        import_paths.append(str(project_root))
    sys.path[:0] = [path for path in dict.fromkeys(import_paths) if path not in sys.path]

    try:
        payload = _load_config_and_artifacts(
            module=args.module,
            symbol=args.symbol,
            project_root=project_root,
            artifacts_path=(
                Path(args.artifacts_path).expanduser().resolve() if args.artifacts_path else None
            ),
        )
        print(json.dumps(payload))
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps(
                {
                    "status": "failed",
                    "code": "STACKEMIC_METADATA_IMPORT_FAILED",
                    "error": f"{type(exc).__name__}: {exc}",
                    "location": _failure_location(exc, project_root),
                }
            )
        )
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
