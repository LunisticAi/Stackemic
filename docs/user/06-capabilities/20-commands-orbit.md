# Run commands

The `Commands` Orbit runs programs in a workspace, under one policy, with a timeout and an output limit.
`stackemic` installs it. It works when you pass it.

```text
run([...]) ─▶ policy ─▶ program in the workspace ─▶ CommandResult
                │                 │
             refused       timeout, output limit, or cancelled request:
                           the program and its child processes get SIGTERM,
                           then SIGKILL after at most 2 seconds
```

## Run a program from an endpoint

```python title="app.py"
import sys

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.commands import CommandPolicy, Commands

class Checks(Stack(BaseModel)):
    """Check the Python files of the workspace."""

    __route__ = "checks"

    @GET("syntax")
    async def syntax(self, file: str) -> dict[str, bool | str]:
        """Compile one file and return the last line that Python wrote."""
        result = await self.ctx.orbits.commands.run([sys.executable, "-m", "py_compile", file])
        lines = result.stderr.strip().splitlines()
        return {"ok": result.ok, "message": lines[-1] if lines else "no errors"}

    @GET("shell")
    async def shell(self, script: str) -> str:
        """Run a shell script. The policy of this application refuses it."""
        result = await self.ctx.orbits.commands.run(["sh", "-c", script])
        return result.stdout

api = Stackemic(
    "checks",
    stacks=[Checks],
    orbits=[Commands(policy=CommandPolicy(inline_scripts="refuse"), timeout=10)],
    database=SQLite,
)
```

With a correct file, a file with an error, and a shell script, the endpoints give:

```text
good.py: {'ok': True, 'message': 'no errors'}
bad.py:  {'ok': False, 'message': 'SyntaxError: invalid syntax'}
shell:   The command is refused: it runs the shell sh. CommandPolicy(inline_scripts="allow") accepts it
```

`examples/commands_orbit.py` runs this application without user accounts. By default, an endpoint needs a signed-in user.

A program that fails gives a result with `ok=False`. Pass `check=True` to raise `CommandFailedError`
instead.

## Choose the policy

A shell or inline code, such as `sh -c` or `python -c`, can run anything, so the policy cannot check it.



| `CommandPolicy(inline_scripts=...)` | A shell or inline code |
| --- | --- |
| `"warn"` (default) | Runs, with a `CommandPolicyWarning`. |
| `"refuse"` | Raises `CommandPolicyError`, status 403. |
| `"allow"` | Runs. |



The policy also refuses a working directory outside the workspace. It is not a sandbox: a program that
it accepts has the rights of your application.

A program receives only basic variables, such as `PATH`, `HOME`, and `LANG`, so your secrets stay in the
application. Name the others that it needs, or give a value for one command:

```python
orbits=[Commands(policy=CommandPolicy(environment=("NODE_ENV",)))]

await self.ctx.orbits.commands.run(["npm", "test"], environment={"CI": "1"})
```

## Set the limits



| Option of `Commands(...)` and `run(...)` | Default | At the limit |
| --- | --- | --- |
| `timeout` | 30 seconds | `CommandTimeoutError`, status 504 |
| `output_limit` | 32 MiB for each output | `CommandOutputLimitError`, status 500 |



A stopped program can clean up before it ends. On Windows, the process tree ends at once. The two
errors keep the output that was read in `error.result`.

With `truncate=True`, a large output does not stop the program. The result keeps the first
`output_limit` bytes of each output, and `stdout_size` tells how much the program wrote:

```python
@GET("preview")
async def preview(self) -> tuple[str, int, bool]:
    result = await self.ctx.orbits.commands.run(
        [sys.executable, "script.py"], output_limit=10, truncate=True
    )
    return result.stdout, result.stdout_size, result.truncated
```

For a script that prints 5000 times the letter `x`, it returns:

```text
('xxxxxxxxxx', 5001, True)
```

`with_limits` returns a client with other limits, for several calls:

```python
slow = self.ctx.orbits.commands.with_limits(timeout=180)
```

## See a command before it runs

`approve` applies the policy and starts nothing. It returns an `ApprovedCommand` with the two groups of
variables apart:

```python
command = await self.ctx.orbits.commands.approve(["git", "status"], environment={"GIT_PAGER": "cat"})
command.own_environment  # {'GIT_PAGER': 'cat'}
command.inherited_environment  # PATH, HOME, and the other variables that the policy lets through
command.environment  # both; an own value wins
```

A program that does not exist raises `CommandNotFoundError`, status 503.

## Use it without an application

```python title="version.py"
from stackemic.orbits.commands import SyncCommandClient

commands = SyncCommandClient(".", timeout=2)
print(commands.run(["git", "--version"], check=True).stdout)
```

`CommandClient` is the async form. `Commands` publishes no endpoint of its own: a public endpoint that
runs any program would give your server to its callers. Write one endpoint for each command.
