# stackemic-fastmcp-relay

Native stdio relay for installed Stackemic MCP servers.

The wheel installs one binary, `stackemic-fastmcp`, in the scripts directory of the environment. The installed `<app>-mcp` command and agent configurations start it. One relay process serves one MCP client session. It forwards JSON-RPC messages between stdio and the application runtime over loopback HTTP.

The relay contains no runtime logic. A short Python resolver (`stackemic.adapters.fastmcp.resolve`), from the `stackemic-fastmcp` package in the same environment, finds or starts the runtime and saves the target. The next relay connects from the saved target without Python while the installation, the application context file, and the runtime stay the same. The relay starts the resolver when there is no such target, and when the runtime refuses the current one.

Do not install this package by itself: `stackemic-fastmcp` installs it.

Supported wheel platforms:

| System | Processors |
| --- | --- |
| Linux, glibc 2.28 or later | x86_64, aarch64 |
| Linux, musl 1.2 or later | x86_64, aarch64 |
| macOS | arm64, x86_64 |
| Windows | x86_64, arm64 |

On another platform, pip and uv build the relay from the source distribution. This needs a Rust
toolchain.

License: MPL-2.0. Source: [LunisticAi/Stackemic](https://github.com/LunisticAi/Stackemic).
