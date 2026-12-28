from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import MISSING
from typing import Any, ClassVar, Mapping, get_origin


class _Unset:
    pass


UNSET = _Unset()


class OptionSpec:
    __slots__ = ("default", "default_factory")

    def __init__(self, *, default: Any = UNSET, default_factory: Any = UNSET) -> None:
        if default is not UNSET and default_factory is not UNSET:
            raise TypeError("option() cannot set both default and default_factory")
        self.default = default
        self.default_factory = default_factory


def option(*, default: Any = UNSET, default_factory: Any = UNSET) -> OptionSpec:
    return OptionSpec(default=default, default_factory=default_factory)


class _FieldDef:
    __slots__ = ("name", "annotation", "required", "default", "default_factory")

    def __init__(
        self, name: str, annotation: Any, required: bool, default: Any, default_factory: Any
    ) -> None:
        self.name = name
        self.annotation = annotation
        self.required = required
        self.default = default
        self.default_factory = default_factory


def _is_classvar(annotation: Any) -> bool:
    return get_origin(annotation) is ClassVar


def _is_mutable(value: Any) -> bool:
    return isinstance(value, (dict, list, set, bytearray))


def _collect_fields(cls: type[Any]) -> list[_FieldDef]:
    merged: dict[str, Any] = {}
    defaults: dict[str, Any] = {}
    for base in reversed(cls.__mro__):
        merged.update(inspect.get_annotations(base, eval_str=True))
        defaults.update(getattr(base, "__dict__", {}))

    fields: list[_FieldDef] = []
    for name, annotation in merged.items():
        if name.startswith("_") or _is_classvar(annotation):
            continue
        if name == "name" and any(parent.__name__ == "ConfiguredPlugin" for parent in cls.__mro__):
            continue
        raw_default = defaults.get(name, MISSING)
        if isinstance(raw_default, OptionSpec):
            if raw_default.default is not UNSET:
                if _is_mutable(raw_default.default):
                    raise TypeError(
                        f"Mutable default for option '{name}' is not allowed; use option(default_factory=...)"
                    )
                fields.append(_FieldDef(name, annotation, False, raw_default.default, UNSET))
            elif raw_default.default_factory is not UNSET:
                fields.append(
                    _FieldDef(name, annotation, False, UNSET, raw_default.default_factory)
                )
            else:
                fields.append(_FieldDef(name, annotation, True, UNSET, UNSET))
            continue

        if raw_default is MISSING:
            fields.append(_FieldDef(name, annotation, True, UNSET, UNSET))
            continue

        if _is_mutable(raw_default):
            raise TypeError(
                f"Mutable default for option '{name}' is not allowed; use option(default_factory=...)"
            )
        fields.append(_FieldDef(name, annotation, False, raw_default, UNSET))

    return fields


class ConfiguredRecord:
    __option_fields__: ClassVar[tuple[_FieldDef, ...]] = ()
    __frozen_options__: ClassVar[bool] = True

    def __init_subclass__(cls, *, frozen: bool = True, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.__option_fields__ = tuple(_collect_fields(cls))
        cls.__frozen_options__ = frozen

    def __init__(self, **kwargs: Any) -> None:
        object.__setattr__(self, "_options_frozen", False)
        fields = self.__class__.__option_fields__
        allowed = {f.name for f in fields}
        unknown = sorted(set(kwargs) - allowed)
        if unknown:
            raise TypeError(f"Unknown option(s): {', '.join(unknown)}")

        missing: list[str] = []
        for field in fields:
            if field.name in kwargs:
                value = kwargs[field.name]
            elif field.default is not UNSET:
                value = field.default
            elif field.default_factory is not UNSET:
                value = field.default_factory()
            else:
                missing.append(field.name)
                continue
            object.__setattr__(self, field.name, value)

        if missing:
            joined = ", ".join(missing)
            raise TypeError(f"Missing required option(s): {joined}")

        validator = getattr(self, "validate_options", None)
        if callable(validator):
            validator()

        object.__setattr__(self, "_options_frozen", True)

    def __setattr__(self, name: str, value: Any) -> None:
        if getattr(self, "_options_frozen", False) and self.__class__.__frozen_options__:
            raise TypeError(f"{self.__class__.__name__} instances are frozen")
        object.__setattr__(self, name, value)


class ConfiguredPlugin(ConfiguredRecord):
    name: ClassVar[str]

    def __init_subclass__(cls, *, name: str, frozen: bool = True, **kwargs: Any) -> None:
        super().__init_subclass__(frozen=frozen, **kwargs)
        cls.name = name

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if not args:
            super().__init__(**kwargs)
            return
        if len(args) != 1:
            raise TypeError(
                f"{self.__class__.__name__}() positional arguments are not supported "
                "(except a single `config` value when `config` is the only required option)"
            )
        fields = tuple(self.__class__.__option_fields__)
        if not any(field.name == "config" for field in fields):
            raise TypeError(
                f"{self.__class__.__name__}() positional arguments are not supported "
                "(except a single `config` value for plugins defining a `config` option)"
            )
        if "config" in kwargs:
            raise TypeError("config provided as both positional and keyword argument")
        kwargs["config"] = args[0]
        super().__init__(**kwargs)


def plugin_options(plugin: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in getattr(plugin.__class__, "__option_fields__", ()):  # type: ignore[attr-defined]
        out[field.name] = to_option_payload(getattr(plugin, field.name))
    return out


def to_option_payload(value: Any) -> Any:
    if isinstance(value, ConfiguredRecord):
        return {
            f.name: to_option_payload(getattr(value, f.name))
            for f in value.__class__.__option_fields__
        }
    if isinstance(value, Mapping):
        return {str(k): to_option_payload(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, set)):
        return [to_option_payload(v) for v in value]
    if callable(value):
        return {
            "kind": "callable",
            "module": getattr(value, "__module__", type(value).__module__),
            "name": getattr(
                value, "__qualname__", getattr(value, "__name__", type(value).__name__)
            ),
        }
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return {
        "kind": "object",
        "module": type(value).__module__,
        "name": type(value).__qualname__,
    }


def plugin_configuration_fingerprint(plugin: Any) -> str:
    """Return a stable, non-secret identity for effective plugin options."""
    explicit = getattr(plugin, "__stackemic_configuration_fingerprint__", None)
    if callable(explicit):
        explicit = explicit()
    if explicit is not None:
        options = {"explicit": _fingerprint_value(explicit)}
    else:
        fields = tuple(getattr(plugin.__class__, "__option_fields__", ()) or ())
        if fields:
            option_values = {str(field.name): getattr(plugin, field.name) for field in fields}
        else:
            option_values = _public_plugin_values(plugin)
        options = _fingerprint_value(option_values)
    payload = {
        "plugin": f"{type(plugin).__module__}:{type(plugin).__qualname__}",
        "options": options,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _public_plugin_values(plugin: Any) -> dict[str, Any]:
    try:
        attributes = vars(plugin)
    except TypeError:
        attributes = {}
    names = {str(name) for name in attributes if not str(name).startswith("_")}
    for cls in type(plugin).__mro__:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        names.update(
            str(name) for name in slots if isinstance(name, str) and not name.startswith("_")
        )
    values: dict[str, Any] = {}
    for name in sorted(names):
        try:
            values[name] = getattr(plugin, name)
        except (AttributeError, TypeError):
            continue
    return values


def _fingerprint_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if callable(value):
        return {
            "kind": "callable",
            "module": getattr(value, "__module__", type(value).__module__),
            "name": getattr(
                value, "__qualname__", getattr(value, "__name__", type(value).__name__)
            ),
            "identity": id(value),
        }
    if isinstance(value, Mapping):
        return {
            "kind": "mapping",
            "items": [
                (_fingerprint_value(key), _fingerprint_value(item))
                for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            ],
        }
    if isinstance(value, (tuple, list)):
        return {"kind": type(value).__name__, "items": [_fingerprint_value(item) for item in value]}
    if isinstance(value, (set, frozenset)):
        items = [_fingerprint_value(item) for item in value]
        return {"kind": type(value).__name__, "items": sorted(items, key=str)}
    return {
        "kind": "object",
        "module": type(value).__module__,
        "name": type(value).__qualname__,
        "identity": id(value),
    }
