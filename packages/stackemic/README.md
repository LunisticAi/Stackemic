# Stackemic core

Stackemic is a Python framework for building, composing, and serving model-backed application
surfaces across HTTP, MCP, CLI, and in-process adapters.

This is the core distribution, `stackemic-core`. Most users install `stackemic`, the product
distribution, which includes this core:

```bash
pip install stackemic
```

Adapters and plugins are published as companion distributions and are selected explicitly for each
application.

Install the separate developer tooling distribution for coding agents:

```bash
pip install "stackemic-mcp>=0.3,<0.4"
stackemic-mcp --project-root /absolute/path/to/project
```

Documentation: <https://github.com/LunisticAi/Stackemic/tree/main/docs>

Source: <https://github.com/LunisticAi/Stackemic>
