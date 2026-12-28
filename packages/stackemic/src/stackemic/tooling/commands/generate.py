"""Command-level generation helpers for Stackemic CLI."""

from __future__ import annotations

import re
import sys
from argparse import Namespace
from pathlib import Path
from typing import List, Tuple

from .catalog import (
    generate_json_for_stack,
    generate_markdown_for_stack,
)

_FIELD_TYPE_IMPORTS = {
    name: f"from {module} import {name}"
    for module, names in {
        "datetime": ("date", "datetime", "time", "timedelta"),
        "decimal": ("Decimal",),
        "typing": ("Any", "Literal", "Optional"),
        "uuid": ("UUID",),
    }.items()
    for name in names
}


def _simple_generate(args: Namespace) -> int:
    """Generate a model scaffold."""
    name = args.name
    tablename = args.tablename or name.lower() + "s"
    output = args.output or f"models/{name.lower()}.py"

    fields: List[Tuple[str, str]] = []
    if args.fields:
        for field_def in args.fields:
            if ":" not in field_def:
                print(f"Invalid field definition: {field_def}")
                print("Expected format: name:type (e.g., 'email:str')")
                return 1
            field_name, field_type = field_def.split(":", 1)
            fields.append((field_name.strip(), field_type.strip()))

    named = {word for _, field_type in fields for word in re.findall(r"\w+", field_type)}
    imports = [
        *(line for name_, line in _FIELD_TYPE_IMPORTS.items() if name_ in named),
        "from stackemic import BaseModel, GET, POST, Session, Stack",
        "from stackemic.schema import Mapped, mapped_column, String",
    ]
    plugin_names: List[str] = []

    if args.timestamps:
        imports.append("from stackemic.plugins.timestamps import Timestamps")
        plugin_names.append("Timestamps()")
    if args.soft_delete:
        imports.append("from stackemic.plugins.soft_delete import SoftDelete")
        plugin_names.append("SoftDelete()")

    class_def = f"class {name}(Stack(BaseModel)):"

    lines: List[str] = []
    lines.append('"""Auto-generated Stackemic model."""')
    lines.append("")
    for imp in imports:
        lines.append(imp)
    lines.append("")
    lines.append("")
    lines.append(class_def)
    lines.append(f'    __tablename__ = "{tablename}"')
    lines.append("")

    if fields:
        for field_name, field_type in fields:
            lines.append(f"    {field_name}: {field_type}")
        lines.append("")

    lines.append("    def get(self):")
    lines.append(f'        """List all {tablename}."""')
    lines.append(f"        return Session.query({name}).all()")
    lines.append("")
    # Every generated field is required: the model declares no defaults.
    post_params = "".join(f", {field_name}: {field_type}" for field_name, field_type in fields)
    row_args = ", ".join(f"{field_name}={field_name}" for field_name, _ in fields)
    lines.append(f"    def post(self{post_params}):")
    lines.append(f'        """Create a new {name.lower()}."""')
    lines.append(f"        row = {name}({row_args})")
    lines.append("        Session.add(row)")
    lines.append("        Session.commit()")
    lines.append("        return row")
    lines.append("")

    if plugin_names:
        names = ", ".join(plugin_names)
        lines.append("")
        lines.append("# Unified plugin wiring:")
        lines.append("from stackemic import Stackemic")
        lines.append("from stackemic.databases import SQLite")
        if args.timestamps:
            lines.append("from stackemic.plugins.timestamps import Timestamps")
        if args.soft_delete:
            lines.append("from stackemic.plugins.soft_delete import SoftDelete")
        lines.append("")
        lines.append("# In your app bootstrap file:")
        lines.append('# database = SQLite("app.db")')
        lines.append("# api = Stackemic(")
        lines.append('#     "app",')
        lines.append(f"#     stacks=[{name}],")
        lines.append("#     database=database,")
        lines.append(f"#     plugins=[{names}],")
        lines.append("# )")
        lines.append("")

    code = "\n".join(lines)

    output_path = Path(output)
    if not args.force and output_path.exists() and output_path.read_text("utf-8") != code:
        print(
            f"{output_path} exists and has other content. "
            "Choose another file with --output, or replace it with --force.",
            file=sys.stderr,
        )
        return 1
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(code)

    print(f"Generated model: {output_path}")
    print("")
    print("Model includes:")
    print(f"  - Table: {tablename}")
    if fields:
        print(f"  - Fields: {', '.join(f[0] for f in fields)}")
    if plugin_names:
        print(f"  - Plugins: {', '.join(plugin_names)}")
    print("  - Endpoints: GET (list), POST (create)")
    return 0


__all__ = [
    "_simple_generate",
    "generate_markdown_for_stack",
    "generate_json_for_stack",
]
