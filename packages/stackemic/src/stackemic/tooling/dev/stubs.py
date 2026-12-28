"""
Stub generator for Stackemic endpoints.

Emits .pyi files so IDEs and static checkers can see dynamically inferred endpoints.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from ..cli import generate_json_for_stack  # type: ignore


def _sanitize_ident(name: str) -> str:
    ident = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in name)
    if ident and ident[0].isdigit():
        ident = f"_{ident}"
    return ident or "endpoint"


def generate_stubs(
    stack_factory: Any,
    models: Iterable[Any],
    *,
    base_url: str = "",
    out_dir: Path | str = "stubs",
) -> Path:
    """
    Generate .pyi stubs for inferred endpoints.

    Args:
        stack_factory: Stack factory callable.
        models: iterable of StackemicModel/Stack classes.
        base_url: optional base URL for OpenAPI paths (for consistency).
        out_dir: output directory to write stubs into.
    """
    out_path = Path(out_dir).expanduser().resolve()
    out_path.mkdir(parents=True, exist_ok=True)

    router = generate_json_for_stack(stack_factory, list(models), base_url=base_url)
    primary = router.get("primary") or {}
    surfaces = router.get("surfaces") or []
    companions = router.get("companions") or []
    constellation_classes = router.get("constellation_classes") or []

    entries = []

    def ingest(entry: dict[str, Any]) -> None:
        try:
            name = entry.get("name") or ""
            methods = entry.get("methods") or {}
            entries.append((name, methods))
        except Exception:
            return

    ingest(primary if isinstance(primary, dict) else {})
    for group in (surfaces, companions, constellation_classes):
        if isinstance(group, list):
            for item in group:
                if isinstance(item, dict):
                    ingest(item)

    lines = [
        "from typing import Any, Awaitable, Iterable, Iterator",
        "",
    ]

    for model_name, methods in entries:
        if not model_name:
            continue
        sanitized_model = _sanitize_ident(model_name)
        lines.append(f"class {sanitized_model}:")
        if not methods:
            lines.append("    ...")
            continue
        for meth_name, spec in methods.items():
            try:
                http = (spec.get("http_method") or spec.get("method") or "GET").upper()
                return_type = "Any"
                if http == "GET":
                    return_type = "Any"
                sig = f"def {_sanitize_ident(meth_name)}(self, *args: Any, **kwargs: Any) -> Awaitable[{return_type}]: ..."
                lines.append("    " + sig)
            except Exception:
                continue
        lines.append("")

    stub_file = out_path / "stackemic_endpoints.pyi"
    stub_file.write_text("\n".join(lines), encoding="utf-8")
    return stub_file


__all__ = ["generate_stubs"]
