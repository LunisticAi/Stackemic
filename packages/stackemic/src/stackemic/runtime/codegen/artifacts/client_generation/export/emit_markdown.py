from __future__ import annotations

from typing import Any

from .emit_json import emit_json_for_stack
from .errors import ExportMetadataError


def emit_markdown_for_stack(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    ignore_models: list[str] | None = None,
) -> str:
    try:
        payload = emit_json_for_stack(
            stack_factory,
            models,
            base_url=base_url,
            ignore_models=ignore_models,
        )

        lines: list[str] = ["# API Endpoints Overview", ""]
        lines.append(f"Generated: {payload.get('generated_at', '')}")
        lines.append("")

        primary = payload.get("primary")
        if isinstance(primary, dict):
            lines.append(
                f"## Primary: {primary.get('name', 'Unknown')} (table: `{primary.get('table', '')}`)"
            )
            methods = primary.get("methods")
            if isinstance(methods, dict):
                for method_name, spec in methods.items():
                    if not isinstance(spec, dict):
                        continue
                    lines.append(f"- {spec.get('http_method', 'GET')} `{spec.get('path', '')}`")
                    doc = spec.get("doc")
                    if isinstance(doc, dict) and doc.get("summary"):
                        lines.append(f"  - Summary: {doc['summary']}")
            lines.append("")

        plugins = payload.get("plugins")
        if isinstance(plugins, list) and plugins:
            lines.append("## Plugin Tables")
            for plugin in plugins:
                if not isinstance(plugin, dict):
                    continue
                lines.append(
                    f"- {plugin.get('name', 'Plugin')} (table: `{plugin.get('table', '')}`)"
                )
            lines.append("")

        caps = payload.get("capabilities")
        if isinstance(caps, dict) and caps:
            lines.append("## Capabilities")
            for method_name, method_caps in sorted(caps.items()):
                lines.append(f"- {method_name}: {', '.join(str(v) for v in method_caps)}")
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"
    except ExportMetadataError:
        raise
    except Exception as exc:
        raise ExportMetadataError(
            "Failed to generate Markdown export payload.",
            details={"exception_type": type(exc).__name__},
        ) from exc


__all__ = ["emit_markdown_for_stack"]
