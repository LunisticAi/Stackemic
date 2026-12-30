# Serve remote MCP clients

Publish one MCP server on a public HTTPS address. Your identity provider signs the users in, and each
tool runs as your own user, with the same roles and permissions as over HTTP.

```mermaid
sequenceDiagram
    participant C as MCP client
    participant S as Your server
    participant I as Identity provider
    C->>S: POST /mcp/shop
    S-->>C: 401 with WWW-Authenticate
    C->>S: GET /.well-known/oauth-protected-resource/mcp/shop
    S-->>C: resource and authorization server
    C->>I: sign in (OAuth with PKCE)
    I-->>C: access token for https://shop.example.com/mcp/shop
    C->>S: POST /mcp/shop with the token
    S->>S: verify the token, external_user, permissions
    S-->>C: tool result
```

Stackemic verifies tokens. It is not an identity provider: use one that issues signed JWT access
tokens whose audience is the address of your server.

## Write the application

`Auth` also signs the tokens of your own sign-in route, so it needs a secret:

```bash
export AUTH_SECRET="$(uv run python -c 'import secrets; print(secrets.token_urlsafe(48))')"
```

```python title="app.py"
import os
from pathlib import Path

from sqlalchemy import select
from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter, OAuthIssuer
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig, VerifiedIdentity
from stackemic.plugins.auth.providers import JWTConfig
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column

class Member(BaseModel):
    __tablename__ = "members"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject: Mapped[str] = mapped_column(String(255), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)

class Account(Stack(Member)):
    @GET("who", auth=True)
    def who(self) -> dict[str, str]:
        return {"subject": self.current_user.subject}

def member_of(identity: VerifiedIdentity) -> Member | None:
    statement = select(Member).where(Member.subject == identity.subject)
    return Session.execute(statement).scalar_one_or_none()

api = Stackemic(
    "shop",
    stacks=[Account],
    database=SQLite("shop.db"),
    project_root=Path(__file__).parent,
    adapters=["starlette", FastMCPAdapter()],
    plugins=[
        Auth(
            AuthConfig(
                jwt=JWTConfig(secret_key=os.environ["AUTH_SECRET"]),
                user_model=Member,
                external_user=member_of,
            )
        )
    ],
    public_origin="https://shop.example.com",
)
api.fastmcp.server(
    "shop",
    endpoints="Account.who",
    access="required",
    auth=OAuthIssuer(
        issuer="https://id.example.com",
        jwks_uri="https://id.example.com/.well-known/jwks.json",
    ),
)

public = api.fastmcp.public_app("shop")
```

`external_user` receives a `VerifiedIdentity` (`issuer`, `subject`, `client_id`, `claims`; never the
token). Return the user, or `None` to refuse. It can be `def` or `async def`.

## Start the public listener

A production app verifies its schema and does not create it. Prepare the tables first, as in
[Schema Lifecycle](../09-operate/05-schema-lifecycle.md). Each member also needs a row whose `subject` is
the subject of the identity provider.

`public_app` serves only the named servers and their metadata. It has no REST route and no runtime
tool, so it is the listener to expose:

```bash
uv run uvicorn app:public --host 127.0.0.1 --port 8001
```

Publish only the MCP path and its metadata path through your proxy. Keep the `Host` header. With
Caddy:

```text title="Caddyfile"
shop.example.com {
    @mcp path /mcp/shop /mcp/shop/* /.well-known/oauth-protected-resource/mcp/shop
    handle @mcp {
        reverse_proxy 127.0.0.1:8001
    }
    respond 404
}
```

## Call it

A FastMCP client opens the browser for the sign-in:

```python title="caller.py"
import asyncio

from fastmcp import Client

async def main() -> None:
    async with Client("https://shop.example.com/mcp/shop", auth="oauth") as client:
        result = await client.call_tool("account_who", {})
        print(result.structured_content)

asyncio.run(main())
```

For a member whose `subject` is `user-1`, it prints `{'subject': 'user-1'}`. Some providers need a
registered client ID instead of dynamic registration: configure it in your client.

## Choose the credential



| Caller | Server setting | `AuthConfig` setting |
| --- | --- | --- |
| A client that finds the sign-in itself | `auth=OAuthIssuer(...)` | `external_user` |
| A script that already has a token of your provider | `access="required"` | `external_issuers`, `external_user` |
| A script or an agent with an API key | `access="required"` | `api_keys` |



A server with `auth=` accepts only the tokens of that provider. Give the other callers a second server.
See [Auth](../07-plugins/02-auth.md).

### Call it from a web page

Name the frontend in `Stackemic(cors={"allow_origins": ["https://app.example.com"]})`. The page can then
call the application, its MCP servers, and `public_app`, and it can read `Mcp-Session-Id` and
`WWW-Authenticate`. Another origin gets `403` from an MCP server.

## What a caller gets back



| Answer | Cause | Do this |
| --- | --- | --- |
| `401` with `WWW-Authenticate: Bearer` | No token | Sign in |
| `401` with `error="invalid_token"` | Wrong issuer, audience or signature, or expired token | Check `OAuthIssuer` and the audience at the provider |
| Tool error `403` | `external_user` returned `None`, the user is inactive, or a permission is missing | Create or activate the user; grant the permission |
| Tool error `403 workspace_path_refused` | A path argument is outside `workspace_roots` | Send a path inside a root, or a project identifier |
| `404` | A path that the public listener does not serve | Use `/mcp/<server>` |
| `421` | The `Host` header is not the public host | Keep the `Host` header in the proxy, or add the name to `allowed_hosts` |



## Rules for remote callers

**Name projects, not paths.** A remote client does not share your file system. Make your tools take a
stable project identifier and map it to a directory on the server. When a tool must take a path, check
it with `self.plugins.mcp.workspaces.resolve(path)`: over HTTP it must stay inside `workspace_roots`.

## Limits

- A loopback address is not an identity. A request that arrives through a tunnel or a node network
  forward also comes from loopback. Do not grant access because of the client address.
- A raw TCP forward to the development app reaches its runtime tools. Forward the `public_app` listener.
- A password change does not revoke a token of your identity provider. Deactivate the user, or revoke
  the token at the provider.
- One process: MCP sessions and result snapshots live in memory. For several processes, set
  `http_app_options={"stateless_http": True}` and `tool_content={"decomposition": "never"}`.

## Related guides

- [FastMCP](../08-adapters/03-fastmcp.md): server options, transports and results.
- [Auth](../07-plugins/02-auth.md): users, roles and permissions.
- [Security](../09-operate/02-security.md): the trust model.
