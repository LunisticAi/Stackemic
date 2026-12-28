"""Loading of installed Stackemic application exports.

An application has one of two layouts, and its entry-point values name it:

- Flat layout: ``app.py``, ``cli.py`` and ``mcp.py`` are root files of the project.
  Each entry point declares the canonical resolver value of this module. The
  files ship in a private payload and execute under a private owner-specific
  module namespace, so a local ``mcp.py`` can never shadow the installed MCP SDK.
- src layout: the application root is the package ``src/<package>/``, and the
  interface modules are flat files at its top. Each entry point names its module
  (``<package>.app:api``, ``<package>.cli:cli``). The modules import normally;
  the loader only checks that the file belongs to the declaring distribution.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import stat
import sys
import threading
from pathlib import Path
from types import ModuleType
from typing import Any, cast
from urllib.parse import urlsplit

from packaging.utils import canonicalize_name

from stackemic.paths.file_url import path_from_file_url

from .layout import application_root_modules, require_application_layout

APPLICATION_EXPORT_VALUE = "stackemic.runtime.application_service.file_exports:application"
ADAPTER_APPLICATION_EXPORT_VALUE = (
    "stackemic.runtime.application_service.file_exports:adapter_application"
)
APPLICATION_MODULE_NAME = "app"
APPLICATION_EXPORT_NAME = "api"
PAYLOAD_DIRECTORY = "_stackemic_applications"
PRIVATE_NAMESPACE_PREFIX = "_stackemic_application_"

application = object()
adapter_application = object()

_EXECUTION_LOCK = threading.RLock()
_MISSING = object()
_MODULE_CACHE: dict[tuple[str, ...], ModuleType] = {}
_SIBLING_MODULE_CACHE: dict[tuple[tuple[str, ...], str], ModuleType] = {}
_LAYOUT_CHECKED: set[tuple[str, ...]] = set()
_RESERVED_FLAT_MODULES = frozenset({"app", "cli", "mcp", "workers"})


def application_payload_key(distribution_name: str, owner_name: str) -> str:
    """Return the private payload directory identity for one application."""

    payload = f"{canonicalize_name(distribution_name)}\0{owner_name}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def package_export(value: str) -> tuple[str, str, str] | None:
    """Parse a src-layout export value ``'<package>.<module>:<attribute>'``.

    Return ``(package, module, attribute)``, or ``None`` for any other value.
    """

    module_path, separator, attribute = value.strip().partition(":")
    package, dot, module = module_path.partition(".")
    if not separator or not dot:
        return None
    if not (package.isidentifier() and module.isidentifier() and attribute.isidentifier()):
        return None
    return package, module, attribute


def application_package(value: str) -> str | None:
    """Return ``<package>`` when ``value`` is the src-layout application export."""

    parsed = package_export(value)
    if parsed is None or parsed[1:] != (APPLICATION_MODULE_NAME, APPLICATION_EXPORT_NAME):
        return None
    return parsed[0]


def is_application_export_value(value: str) -> bool:
    """Whether ``value`` is a valid ``stackemic.apps`` entry-point value."""

    return value.strip() == APPLICATION_EXPORT_VALUE or application_package(value) is not None


def parse_adapter_export_name(entry_point_name: str) -> tuple[str, str, str | None]:
    """Parse ``'<owner-length>-<owner>.<interface>[.<export>]'`` entry-point names.

    The optional export segment names a Python attribute on the interface
    module. It is not a public surface identity and grants no access.
    """

    length_text, separator, declaration = entry_point_name.partition("-")
    if not separator or not length_text.isdecimal():
        raise ValueError(
            "Adapter application entry point name must use "
            "'<owner-length>-<owner>.<interface>[.<export>]'."
        )
    owner_length = int(length_text)
    if length_text != str(owner_length):
        raise ValueError(
            "Adapter application entry point owner length must use canonical decimal notation."
        )
    if owner_length < 1 or len(declaration) <= owner_length or declaration[owner_length] != ".":
        raise ValueError(
            "Adapter application entry point owner length does not match its encoded owner."
        )
    owner_name = declaration[:owner_length]
    interface_name, export_separator, export_name = declaration[owner_length + 1 :].partition(".")
    if not interface_name.isidentifier():
        raise ValueError(
            "Adapter application interface name must be a valid Python identifier: "
            f"'{interface_name or '<empty>'}'."
        )
    if export_separator and not export_name.isidentifier():
        raise ValueError(
            f"Adapter application export name must be a valid Python identifier: '{export_name}'."
        )
    return owner_name, interface_name, export_name if export_separator else None


def load_application_export(entry_point: Any) -> Any:
    """Load the exact ``api`` export of an installed application."""

    package = application_package(str(getattr(entry_point, "value", "") or ""))
    if package is None:
        _require_canonical_value(entry_point, APPLICATION_EXPORT_VALUE)
    distribution = _require_distribution(entry_point)
    owner_name = str(getattr(entry_point, "name", "") or "").strip()
    if not owner_name:
        raise LookupError("Installed application entry point has no name.")
    if package is not None:
        return _exported_attribute(
            _load_package_module(distribution, package, APPLICATION_MODULE_NAME),
            APPLICATION_EXPORT_NAME,
            description=f"installed application '{owner_name}'",
        )
    module = _load_private_module(
        distribution,
        application_payload_key(_distribution_name(distribution), owner_name),
        APPLICATION_MODULE_NAME,
        alias_name=APPLICATION_MODULE_NAME,
    )
    return _exported_attribute(
        module,
        APPLICATION_EXPORT_NAME,
        description=f"installed application '{owner_name}'",
    )


def load_adapter_application_export(entry_point: Any, owner: Any) -> Any:
    """Load one adapter application export of an installed application."""

    value = str(getattr(entry_point, "value", "") or "")
    parsed = package_export(value)
    if parsed is None:
        _require_canonical_value(entry_point, ADAPTER_APPLICATION_EXPORT_VALUE)
    distribution = _require_distribution(entry_point)
    owner_name = str(getattr(owner, "name", "") or "").strip()
    if not owner_name:
        raise TypeError("Adapter application owner must have a non-empty name.")
    name_owner, interface_name, export_name = parse_adapter_export_name(
        str(getattr(entry_point, "name", "") or "")
    )
    if name_owner != owner_name:
        raise LookupError(
            f"Adapter application entry point '{entry_point.name}' encodes owner "
            f"'{name_owner}', which does not match installed app '{owner_name}'."
        )
    package = _distribution_application_package(distribution, owner_name)
    expected_attribute = export_name or interface_name
    if package is not None or parsed is not None:
        expected_value = f"{package}.{interface_name}:{expected_attribute}"
        if package is None or parsed != (package, interface_name, expected_attribute):
            raise LookupError(
                f"Adapter application entry point '{entry_point.name}' must declare "
                + (
                    f"'{expected_value}'"
                    if package is not None
                    else f"'{ADAPTER_APPLICATION_EXPORT_VALUE}'"
                )
                + f"; received '{value}'."
            )
        return _exported_attribute(
            _load_package_module(distribution, package, interface_name),
            expected_attribute,
            description=f"installed adapter application '{entry_point.name}'",
        )
    payload_key = application_payload_key(_distribution_name(distribution), owner_name)
    application_module = _load_private_module(distribution, payload_key, APPLICATION_MODULE_NAME)
    adapter_module = _load_private_module(
        distribution,
        payload_key,
        interface_name,
        alias_name=APPLICATION_MODULE_NAME,
        alias_module=application_module,
    )
    return _exported_attribute(
        adapter_module,
        export_name or interface_name,
        description=f"installed adapter application '{entry_point.name}'",
    )


def application_source_module(owner: Any) -> ModuleType | None:
    """Return the loaded ``app.py`` that exports ``owner`` as ``api``."""

    for module in tuple(sys.modules.values()):
        if not isinstance(module, ModuleType) or vars(module).get("api") is not owner:
            continue
        source = getattr(module, "__file__", None)
        if source and Path(source).name == "app.py":
            return module
    return None


def execute_application_sibling(
    owner: Any, module: ModuleType, interface: str, source: Path, noun: str
) -> None:
    """Execute a file next to ``app.py``, which it imports as ``app``."""

    private_name = f"_stackemic_{interface}_{id(owner):x}"
    spec = importlib.util.spec_from_file_location(private_name, source)
    if spec is None or spec.loader is None:
        raise ImportError(f"{noun} is not importable: {source}")
    definition = importlib.util.module_from_spec(spec)
    previous_app = sys.modules.get("app", _MISSING)
    previous_path = list(sys.path)
    sys.modules["app"] = module
    sys.modules[private_name] = definition
    sys.path.insert(0, str(source.parent))
    try:
        spec.loader.exec_module(definition)
    except BaseException:
        sys.modules.pop(private_name, None)
        raise
    finally:
        sys.path[:] = previous_path
        if previous_app is _MISSING:
            sys.modules.pop("app", None)
        else:
            sys.modules["app"] = cast(ModuleType, previous_app)


def _require_canonical_value(entry_point: Any, expected_value: str) -> None:
    value = str(getattr(entry_point, "value", "") or "")
    if value != expected_value:
        raise LookupError(
            f"Entry point value '{value}' is not supported; installed application exports "
            f"must declare '{expected_value}' (flat layout) or "
            "'<package>.<module>:<attribute>' (src layout)."
        )


def _distribution_application_package(distribution: Any, owner_name: str) -> str | None:
    for entry_point in getattr(distribution, "entry_points", ()) or ():
        if (
            str(getattr(entry_point, "group", "") or "") == "stackemic.apps"
            and str(getattr(entry_point, "name", "") or "") == owner_name
        ):
            return application_package(str(getattr(entry_point, "value", "") or ""))
    return None


def _load_package_module(distribution: Any, package: str, module_name: str) -> ModuleType:
    """Import ``<package>.<module_name>`` after checking that the distribution owns it."""

    qualified = f"{package}.{module_name}"
    with _EXECUTION_LOCK:
        existing = sys.modules.get(qualified)
        if existing is not None:
            _require_distribution_module(
                distribution, package, module_name, getattr(existing, "__file__", None)
            )
            return existing
        try:
            spec = importlib.util.find_spec(qualified)
        except (ImportError, ValueError) as exc:
            raise LookupError(
                f"Application module '{qualified}' is not importable: {type(exc).__name__}: {exc}"
            ) from exc
        if spec is None or not spec.origin:
            raise LookupError(
                f"Application module '{qualified}' is missing from the installed distribution."
            )
        source_path = _require_distribution_module(distribution, package, module_name, spec.origin)
        try:
            return importlib.import_module(qualified)
        except Exception as exc:
            raise ImportError(
                f"Application source file failed to execute: {source_path}: "
                f"{type(exc).__name__}: {exc}"
            ) from exc


def _require_distribution_module(
    distribution: Any, package: str, module_name: str, origin: str | None
) -> Path:
    """Reject a module file that the declaring distribution does not ship."""

    if not origin:
        raise LookupError(f"Application module '{package}.{module_name}' has no source file.")
    source_path = Path(origin)
    _require_regular_file(source_path)
    source_root = _editable_source_root(distribution)
    if source_root is not None:
        _require_within_root(source_path, source_root)
        return source_path
    expected = Path(distribution.locate_file(f"{package}/{module_name}.py"))
    if os.path.realpath(expected) != os.path.realpath(source_path):
        raise LookupError(
            f"Application module '{package}.{module_name}' resolves to '{source_path}', "
            f"not to the file of its installed distribution: '{expected}'."
        )
    return source_path


def _require_distribution(entry_point: Any) -> Any:
    distribution = getattr(entry_point, "dist", None)
    if distribution is None:
        name = str(getattr(entry_point, "name", "") or "<unnamed>")
        raise LookupError(
            f"Entry point '{name}' is not attached to an installed application distribution."
        )
    return distribution


def _distribution_name(distribution: Any) -> str:
    metadata_name = ""
    try:
        metadata_name = str(distribution.metadata["Name"] or "")
    except (KeyError, TypeError, AttributeError):
        metadata_name = ""
    name = metadata_name.strip()
    if not name:
        raise LookupError("Installed application distribution has no canonical name.")
    return str(canonicalize_name(name))


def _load_private_module(
    distribution: Any,
    payload_key: str,
    module_name: str,
    *,
    alias_name: str | None = None,
    alias_module: ModuleType | None = None,
    cache: bool = True,
) -> ModuleType:
    if not module_name.isidentifier():
        raise LookupError(
            f"Application module name must be a valid Python identifier: '{module_name}'."
        )
    private_name = f"{PRIVATE_NAMESPACE_PREFIX}{payload_key}.{module_name}"
    source_path = _source_file_for(distribution, payload_key, module_name)
    cache_scope = _module_cache_scope(distribution, payload_key, source_path.parent)
    cache_key = (*cache_scope, module_name)
    with _EXECUTION_LOCK:
        existing = _MODULE_CACHE.get(cache_key) if cache else None
        if existing is not None:
            sys.modules[private_name] = existing
            return existing
        if cache_scope not in _LAYOUT_CHECKED:
            require_application_layout(source_path.parent)
            _LAYOUT_CHECKED.add(cache_scope)
        spec = importlib.util.spec_from_file_location(private_name, source_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Application source file is not importable: {source_path}.")
        module = importlib.util.module_from_spec(spec)
        previous_alias = (
            sys.modules.get(alias_name, _MISSING) if alias_name is not None else _MISSING
        )
        sibling_names = _flat_sibling_names(source_path.parent)
        previous_siblings = {name: sys.modules.get(name, _MISSING) for name in sibling_names}
        previous_sys_path = list(sys.path)
        _protect_external_mcp_sdk(source_path.parent)
        for sibling_name in sibling_names:
            sibling = _SIBLING_MODULE_CACHE.get((cache_scope, sibling_name))
            if sibling is None:
                sys.modules.pop(sibling_name, None)
            else:
                sys.modules[sibling_name] = sibling
        sys.path.insert(0, str(source_path.parent))
        sys.modules[private_name] = module
        if alias_name is not None:
            sys.modules[alias_name] = alias_module if alias_module is not None else module
        try:
            spec.loader.exec_module(module)
        except BaseException as exc:
            sys.modules.pop(private_name, None)
            if isinstance(exc, Exception):
                raise ImportError(
                    f"Application source file failed to execute: {source_path}: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            raise
        else:
            if cache:
                _MODULE_CACHE[cache_key] = module
            return module
        finally:
            _cache_loaded_siblings(cache_scope, private_name, source_path.parent, sibling_names)
            sys.path[:] = previous_sys_path
            for sibling_name, previous in previous_siblings.items():
                _restore_alias(sibling_name, previous)
            _restore_alias(alias_name, previous_alias)


def _module_cache_scope(
    distribution: Any,
    payload_key: str,
    source_root: Path,
) -> tuple[str, ...]:
    metadata_root = str(getattr(distribution, "_path", "") or "")
    return (
        payload_key,
        str(getattr(distribution, "version", "") or ""),
        os.path.abspath(metadata_root) if metadata_root else "",
        os.path.realpath(source_root),
    )


def _flat_sibling_names(source_root: Path) -> tuple[str, ...]:
    return tuple(sorted(application_root_modules(source_root) - _RESERVED_FLAT_MODULES))


def _protect_external_mcp_sdk(source_root: Path) -> None:
    if not (source_root / "mcp.py").is_file() or "mcp" in sys.modules:
        return
    try:
        importlib.import_module("mcp")
    except ImportError as exc:
        raise ImportError(
            "The installed MCP SDK must be importable before a local mcp.py application export."
        ) from exc


def _cache_loaded_siblings(
    cache_scope: tuple[str, ...],
    private_name: str,
    source_root: Path,
    sibling_names: tuple[str, ...],
) -> None:
    for sibling_name in sibling_names:
        sibling = sys.modules.get(sibling_name)
        sibling_file = getattr(sibling, "__file__", None)
        if sibling is None or sibling_file is None:
            continue
        try:
            Path(os.path.realpath(sibling_file)).relative_to(Path(os.path.realpath(source_root)))
        except ValueError:
            continue
        _SIBLING_MODULE_CACHE[(cache_scope, sibling_name)] = sibling
        sys.modules[f"{private_name.rpartition('.')[0]}.{sibling_name}"] = sibling


def _restore_alias(alias_name: str | None, previous_alias: Any) -> None:
    if alias_name is None:
        return
    if previous_alias is _MISSING:
        sys.modules.pop(alias_name, None)
    else:
        sys.modules[alias_name] = previous_alias


def _source_file_for(distribution: Any, payload_key: str, module_name: str) -> Path:
    source_root = _editable_source_root(distribution)
    if source_root is not None:
        candidate = source_root / f"{module_name}.py"
        _require_within_root(candidate, source_root)
        _require_regular_file(candidate)
        return candidate
    candidate = Path(
        distribution.locate_file(f"{PAYLOAD_DIRECTORY}/{payload_key}/{module_name}.py")
    )
    wheel_root = getattr(distribution, "_path", None)
    if wheel_root:
        _require_within_root(candidate, Path(wheel_root).parent)
    _require_regular_file(candidate)
    return candidate


def _editable_source_root(distribution: Any) -> Path | None:
    read_text = getattr(distribution, "read_text", None)
    if not callable(read_text):
        return None
    try:
        raw = read_text("direct_url.json")
        payload = json.loads(raw) if raw else None
    except (OSError, TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    directory = payload.get("dir_info")
    parsed = urlsplit(str(payload.get("url") or ""))
    if (
        not isinstance(directory, dict)
        or directory.get("editable") is not True
        or parsed.scheme != "file"
        or parsed.netloc not in {"", "localhost"}
    ):
        return None
    source_root = Path(path_from_file_url(str(payload["url"])))
    # Resolve links in the recorded root and its parents, as the runtime identity
    # does, so the loader and the identity read the same files.
    resolved = Path(os.path.realpath(source_root))
    try:
        inspected = os.stat(resolved)
    except OSError as exc:
        raise LookupError(
            f"Editable application source root must be a directory: '{source_root}' "
            f"(resolved: '{resolved}') does not exist."
        ) from exc
    if not stat.S_ISDIR(inspected.st_mode):
        raise LookupError(
            f"Editable application source root must be a directory: '{source_root}' "
            f"(resolved: '{resolved}') is not a directory."
        )
    return resolved


def _require_within_root(candidate: Path, root: Path) -> None:
    resolved_root = Path(os.path.realpath(root))
    resolved_candidate = Path(os.path.realpath(candidate))
    try:
        resolved_candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise LookupError(
            f"Application source file '{candidate}' escapes its distribution root '{root}'."
        ) from exc


def _require_regular_file(candidate: Path) -> None:
    try:
        inspected = os.lstat(candidate)
    except FileNotFoundError as exc:
        raise LookupError(
            f"Application source file is missing from the installed distribution: {candidate}."
        ) from exc
    except OSError as exc:
        raise LookupError(f"Application source file is unavailable: {candidate}.") from exc
    if stat.S_ISLNK(inspected.st_mode):
        raise LookupError(f"Application source file must not be a symlink: {candidate}.")
    if not stat.S_ISREG(inspected.st_mode):
        raise LookupError(f"Application source file must be a regular file: {candidate}.")


def _exported_attribute(module: ModuleType, export_name: str, *, description: str) -> Any:
    try:
        return getattr(module, export_name)
    except AttributeError as exc:
        raise LookupError(f"{description} does not export '{export_name}'.") from exc


__all__ = [
    "ADAPTER_APPLICATION_EXPORT_VALUE",
    "APPLICATION_EXPORT_NAME",
    "APPLICATION_EXPORT_VALUE",
    "APPLICATION_MODULE_NAME",
    "PAYLOAD_DIRECTORY",
    "PRIVATE_NAMESPACE_PREFIX",
    "adapter_application",
    "application",
    "application_package",
    "application_payload_key",
    "application_source_module",
    "execute_application_sibling",
    "is_application_export_value",
    "load_adapter_application_export",
    "load_application_export",
    "package_export",
    "parse_adapter_export_name",
]
