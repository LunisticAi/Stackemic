from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from collections import OrderedDict
from pathlib import Path
from threading import RLock
from types import ModuleType
from typing import Any, Sequence, Type

from .dynamic import DynamicStackImport

DYNAMIC_IMPORT_CACHE_MAX_SIZE = 128
_DYNAMIC_IMPORT_CACHE: OrderedDict[tuple[str, str], ModuleType] = OrderedDict()
_DYNAMIC_IMPORT_CACHE_LOCK = RLock()


class DynamicImportSelectionError(ValueError):
    def __init__(self, message: str, candidates: Sequence[str] = ()):
        super().__init__(message)
        self.candidates = tuple(candidates)


def _compute_content_hash(contents: bytes) -> str:
    return hashlib.sha256(contents).hexdigest()


def _module_identity(resolved_path: Path, contents: bytes) -> str:
    digest = hashlib.sha256()
    digest.update(os.fsencode(resolved_path))
    digest.update(b"\0")
    digest.update(contents)
    return digest.hexdigest()


def _module_name(identity_hash: str) -> str:
    return f"_stackemic_dynamic_{identity_hash}"


def _is_stack_candidate(value: Any) -> bool:
    return (
        isinstance(value, type)
        and hasattr(value, "_factory_models")
        and hasattr(value, "get_config")
        and callable(getattr(value, "get_config"))
    )


def _load_dynamic_module(module_name: str, resolved_path: Path) -> ModuleType:
    existing = sys.modules.get(module_name)
    if existing is not None and str(getattr(existing, "__file__", "")) == str(resolved_path):
        return existing

    spec = importlib.util.spec_from_file_location(module_name, resolved_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for '{resolved_path}'.")

    module = importlib.util.module_from_spec(spec)
    try:
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    except Exception:
        if sys.modules.get(module_name) is module:
            sys.modules.pop(module_name)
        raise

    return module


def _resolve_export(token: DynamicStackImport, module: ModuleType) -> Type[Any]:
    if token.export is not None:
        if not hasattr(module, token.export):
            raise DynamicImportSelectionError(
                f"Dynamic import token '{token.path_template}' requested export '{token.export}' "
                f"but no such symbol exists in module '{getattr(module, '__name__', '<unknown>')}'."
            )

        export = getattr(module, token.export)
        if not isinstance(export, type):
            raise TypeError(
                f"Dynamic import export '{token.export}' is not a class (got {type(export)!r})."
            )
        return export

    candidates = [
        (name, value)
        for name, value in vars(module).items()
        if not name.startswith("_") and isinstance(value, type) and _is_stack_candidate(value)
    ]

    if len(candidates) != 1:
        names = [name for name, _ in candidates]
        if not names:
            raise DynamicImportSelectionError(
                f"Dynamic import module '{token.path_template}' has no exported stack-class candidates.",
                candidates=names,
            )
        raise DynamicImportSelectionError(
            f"Dynamic import module '{token.path_template}' has multiple candidate stack classes: "
            f"{', '.join(names)}.",
            candidates=names,
        )

    return candidates[0][1]


def load_dynamic_stack(
    token: DynamicStackImport,
    resolved_path: str,
) -> tuple[Type[Any], str]:
    path = Path(resolved_path)
    if not path.exists():
        raise FileNotFoundError(f"Dynamic module was not found at '{path}'.")

    canonical_path = path.resolve()
    with _DYNAMIC_IMPORT_CACHE_LOCK:
        contents = canonical_path.read_bytes()
        content_hash = _compute_content_hash(contents)
        cache_key = (str(canonical_path), content_hash)

        module = _DYNAMIC_IMPORT_CACHE.get(cache_key)
        if module is not None:
            _DYNAMIC_IMPORT_CACHE.move_to_end(cache_key)
        else:
            module_name = _module_name(_module_identity(canonical_path, contents))
            module = _load_dynamic_module(module_name, canonical_path)
            _DYNAMIC_IMPORT_CACHE[cache_key] = module
            while len(_DYNAMIC_IMPORT_CACHE) > DYNAMIC_IMPORT_CACHE_MAX_SIZE:
                _, evicted = _DYNAMIC_IMPORT_CACHE.popitem(last=False)
                if sys.modules.get(evicted.__name__) is evicted:
                    sys.modules.pop(evicted.__name__)

    return _resolve_export(token, module), content_hash
