# Install, update, and uninstall the global tools

`stackemic setup` installs the Stackemic tools on your machine and connects them to your coding
agents. `stackemic update` moves them to the newest release, and `stackemic uninstall` reverses
the changes. Your projects keep their own packages ([Install Stackemic](01-install.md)).

## Run the setup

You need [`uv`](https://docs.astral.sh/uv/getting-started/installation/) 0.5 or newer. Then run:

```bash
uvx -q stackemic setup
```

Setup installs nothing before you confirm its plan. `uvx -q stackemic setup --dry-run` shows the
plan and changes nothing.

This plan is for a machine with uv and VS Code, but without Node.js and Stackemic tools. Without
a terminal it prints as plain text. The rows for coding agents are left out.

```text
Stackemic setup 0.3.0
Plan:
  cli       install  - -> 0.3.0  not installed
            included: audit, events, logging, middleware, ratelimit, soft-delete, timestamps
  mcp       install  - -> 0.3.0  not installed
  lsp       skip     not selected
  devtools  skip     not selected
  vscode    install  - -> 0.3.0  not installed
```

`-q` hides the messages of uv.

The installed `stackemic` command runs setup, update, and uninstall again through
`uvx --quiet --isolated --from "stackemic-core[setup]==<version>"`, so a command never
replaces the environment it runs from.

## Answer the steps

An interactive setup runs in this order:

```text
  check the machine
        │
        ▼
  Components ──▶ Agents ──▶ Skills ──▶ Apps ──▶ Plan ──▶ Install
                                                   │
                                                   ├─▶ Back
                                                   ├─▶ Recheck requirements
                                                   └─▶ Cancel: no change
```



| Screen | What you do |
| --- | --- |
| **Components** | Select with Space, continue with Enter. `[x]` is selected, `[ ]` is not. Each line shows `ok` or `warn` and the installed version. Recommended items show `(default)`. |
| **Agents** | Select the coding agents. The step shows only when an agent can be configured. |
| **Skills** | Select the skills. Setup skips this step when you select no agent. |
| **Apps** | Select the installed apps whose [MCP servers](#the-mcp-servers-of-your-apps) the agents get. The step shows only when such an app exists. |
| **Plan** | Read one action per component: `install`, `upgrade`, `keep`, `skip`, or `blocked`. Agent rows show `create`, `update`, `keep`, `remove`, `conflict`, or `blocked`. |
| **Install** | Setup installs the components, then writes the agent entries and skills, then shows a summary. |



- Esc or Left goes back one step, and your answers stay. In the plain text interface, enter `<`
  to go back, or `b` at the plan.
- Cancel at any step changes nothing.
- Each screen shows its step number. Without a configurable agent and without an app, there
  are three steps: components, plan, install. Update and uninstall also have three:
  components, plan, run.
- A failed step does not stop the others. A step is `failed` when the installed version is not
  the target after the run.
- The summary shows results, warnings, the log path, and next commands. `Next:` lines name the
  changed agents to restart.
- On Linux the logs are in `~/.local/state/stackemic/log/`.

## Choose the components

Every target is the release of the setup that runs.



| Id | Component | Installed as | Requires |
| --- | --- | --- | --- |
| `cli` | Stackemic CLI | uv tool `stackemic-core[setup]` with `stackemic` | uv |
| `mcp` | Developer MCP server | uv tool `stackemic-mcp` | uv |
| `lsp` | Language server for editors other than VS Code | uv tool `stackemic-lsp` | uv |
| `devtools` | Web DevTools | global npm package `@lunisticai/stackemic-devtools` | Node.js `>=24.18 <25`, npm `>=11.5.1 <12` |
| `vscode` | VS Code extension | `stackemic.stackemic`, from the release VSIX | `code` 1.116.0 or newer and Python 3.11 to 3.14 on `PATH` |



- The CLI is always installed by setup. It includes the plugins `audit`, `events`, `logging`,
  `middleware`, `ratelimit`, `soft-delete`, and `timestamps`, the four packaged Orbits
  ([Orbits](../05-composition/05-orbits.md)), and no adapter. Projects declare
  their adapters and plugins with `stackemic init`.
- On a new machine, setup preselects `cli`, `mcp`, `devtools`, and `vscode`. Without a usable VS
  Code, it preselects `lsp` in place of `vscode`, because the extension has its own server.
- A component with a missing requirement stays in the list with `warn` and the fix. It is not
  preselected. Installed components stay preselected.
- Setup never installs Node.js, npm, VS Code, or Python. Install the requirement in another
  shell, then select **Recheck requirements** at the plan.
- The VS Code step downloads `stackemic-vscode-<version>-<os>-<arch>-py<X.Y>.vsix` and its
  `.sha256` file from the GitHub release. `<X.Y>` is the Python of the extension.

## Give the tools to your coding agents

Each selected agent gets the Stackemic agent skills. When you install `mcp`, it also gets an MCP
server entry named `stackemic-developer`, which starts `stackemic-mcp` in your project.

```bash title="Two agents, two skills, no prompts"
stackemic setup --yes --agents claude,codex --skills stackemic,stackemic-cli
```



| Agent | Id | MCP entry |
| --- | --- | --- |
| Claude Code | `claude` | `~/.claude.json` |
| Codex | `codex` | `~/.codex/config.toml` |
| OpenCode | `opencode` | `~/.config/opencode/opencode.json` |
| Pi | `pi` | `~/.pi/agent/mcp.json` |
| Cursor | `cursor` | `~/.cursor/mcp.json` |
| GitHub Copilot (VS Code) | `copilot` | `~/.copilot/mcp-config.json` |
| Antigravity | `antigravity` | `~/.gemini/config/mcp_config.json` |
| Kiro | `kiro` | `~/.kiro/settings/mcp.json` |
| Devin (Windsurf) | `devin` | `~/.config/devin/mcp_config.json` |
| Cline CLI | `cline` | `~/.cline/data/settings/cline_mcp_settings.json` |
| Junie | `junie` | `~/.junie/mcp/mcp.json` |
| Amp | `amp` | `~/.config/amp/settings.json` |
| Zed | `zed` | `~/.config/zed/settings.json` |



Skills go to `~/.claude/skills` (Claude Code), `~/.copilot/skills` (Copilot),
`~/.gemini/config/skills` (Antigravity), `~/.kiro/skills` (Kiro), and `~/.agents/skills` (all
others). Some agents read the folders of others, so setup writes each skill once where
all selected agents read it.

`CLAUDE_CONFIG_DIR` (Claude Code), `CODEX_HOME` (the Codex MCP
entry), `XDG_CONFIG_HOME` (OpenCode, Zed), `PI_CODING_AGENT_DIR` (Pi), and `COPILOT_HOME`
(Copilot) change these default paths.

- The installed agents are preselected. You can also select an agent that has only a
  configuration folder.
- Every skill is preselected. Setup copies each skill folder, so it keeps working when uv cleans
  its cache.
- After the run, exactly the selected agents have the entry and the skills. Setup removes its
  own entries from the agents that you cleared, and writes changed ones again.
- Setup takes over an entry with the same name and command, and a skill folder with the same
  skill `name`. Any other item with that name is a conflict.
- Setup saves your choice. Update writes it again, with new skills when you kept all of them.

The agent step ends in one of three ways.



| Result | What happened | Do this |
| --- | --- | --- |
| Written | Every selected agent has its entry and skills | Restart the agents that the `Next:` lines name |
| Blocked | One entry cannot be written now. The others are written. | Apply the fix in the `failed` line, then run `stackemic update` |
| Stopped | A conflict or write error. Every changed file is restored, and the rows show `failed`. | Remove the conflicting item, then run setup again |



## The MCP servers of your apps

When an installed app has MCP servers, setup adds an **Apps** step after the skills. Each
selected app gets its entries in the same agents, as `stackemic mcp setup APP` writes them,
with a credential when a server is closed. For such an app, setup also asks which account
the agents act as.

```bash title="Two apps, no prompts"
stackemic setup --yes --apps shop,blog
```



| Command | Apps |
| --- | --- |
| `--apps shop,blog` | Exactly these apps, with local entries |
| `--no-apps` | Removes the entries of every app |
| `--yes` without these flags | Changes only the apps that are set up |
| `stackemic update` | Writes the entries of each set up app again. Warns 30 days before a credential expires. |
| `stackemic uninstall` of the CLI | Removes the entries and credentials of each app |



- One app that fails does not stop the others. The message names the command to run.
- `stackemic update`, and setup without `--apps`, keep the entries that
  `stackemic mcp setup APP --url` wrote. An app that you name with `--apps` or select in the
  **Apps** step gets local entries.

## Run commands on your application

The global `stackemic` command runs in its own environment, without the packages of your
project. Start application commands with `uv run` in the project folder.

```bash
cd quickstart
uv run stackemic run
```

Do the same for `openapi`, `cli`, `mcp`, and other commands that import your code.
A `stackemic runtime` command acts on the runtime of the installation that you call, in any
folder. The `stackemic` command of an installed application acts on that application.

## Update

```bash
stackemic update
```

Update runs the newest release through `uvx --isolated --from "stackemic-core[setup]@latest"`. That release
upgrades only the installed components. The others show `skip`.

- Update writes the saved agent choice again, also an entry that setup could not write. Without
  a saved choice, it does not change the coding agents.
- If the global CLI has extra adapters or plugins, setup and update remove them. Uninstall
  restores them.

## Uninstall

```bash
stackemic uninstall
```

Setup and update record each component before its first change. Uninstall returns to that
record.



| Before setup | Now | Uninstall action |
| --- | --- | --- |
| Not installed | Installed | `remove` |
| Another version, or other adapters or plugins | Target version | `restore` what was recorded |
| Same as now | Same as before | `keep` |
| No record: you installed it, or setup kept it | Any | `skip` |



- uv tools are restored from their `uv-receipt.toml`: requirements, extras, Python, and index
  options. If setup cannot repeat the receipt, the line shows `blocked` with the remove command.
- DevTools are restored with npm. An install from a local folder cannot be restored.
- The VS Code extension is restored from the release VSIX, with the same digest check. If setup
  installed it, uninstall also deletes its folder `globalStorage/stackemic.stackemic` in the
  default VS Code profile.
- Removing `mcp` also removes its agent entries. Removing `cli` removes the skills. The CLI is
  removed last.
- A complete uninstall leaves only its log. After a failure, the records stay for a new run.

Uninstall keeps uv, Node.js, npm, VS Code, Python, `PATH`, and package caches. To remove an
installed application, use `stackemic tool uninstall`.

## Agents and automation

Setup, update, and uninstall prompt only when a person can answer. They do not prompt when one
of these is true.



| Condition | Typical caller |
| --- | --- |
| `--yes` or `--json` | scripts, agents |
| stdin or stdout is not a terminal | pipes, CI jobs, most agent shells |
| `CI` is set | CI services |
| `STACKEMIC_NO_INPUT` is set | any caller that wants no prompts |
| `CLAUDECODE`, `CODEX_SANDBOX`, `CURSOR_AGENT`, or `GEMINI_CLI` is set | agents in a pseudo-terminal |



A variable set to `0`, `false`, `no`, or nothing does not count. Without prompts, only `--yes`
changes something, and `--dry-run` shows the plan. Any other run stops with exit code `2`:

```text
Interactive input is unavailable (CLAUDECODE is set). Pass --yes for automation.
```

```bash
stackemic setup --yes --only cli,mcp --no-agents
stackemic setup --dry-run --json
stackemic update --yes --json
stackemic uninstall --yes --skip vscode
```



| Option | Commands | Effect |
| --- | --- | --- |
| `--yes` | all three | Apply the plan without prompts |
| `--dry-run` | all three | Show the plan and change nothing. In a terminal, the steps end at the plan. |
| `--json` | all three | Print one JSON object and nothing else. It changes something only with `--yes`. |
| `--only IDS` | all three | Select these components. Setup still adds `cli`. |
| `--skip IDS` | all three | Clear these components |
| `--source CHECKOUT` | setup, update | Install from a source checkout |
| `--vsix PATH` | setup, update | Install this VSIX file |
| `--agents IDS` | setup | Exactly these agents. Default: the installed agents. |
| `--no-agents` | setup | No agent. Removes the entries and skills that setup wrote. |
| `--skills IDS` | setup | Exactly these skills in the chosen agents. Default: every skill. |
| `--no-skills` | setup | No skill. Removes the skills that setup installed. |
| `--apps NAMES` | setup | Exactly these [apps](#the-mcp-servers-of-your-apps). Default: the apps that are set up. |
| `--no-apps` | setup | Removes the MCP entries of every app |



`--json` prints `mode`, `target`, `dry_run`, `requirements`, `plan`, `results`,
`warnings`, `log`, `state` (components with a record), `agents` (`plan`, `results`, `error`,
`next_steps`), `apps`, `exit_code`, and `error` (why the run stopped before a change, or `null`).



| Exit code | Meaning |
| --- | --- |
| `0` | Every selected step succeeded or was kept |
| `1` | A step or agent entry failed, is blocked, or is a conflict |
| `2` | You cancelled, the input ended, `--yes` was missing, or a check stopped the run before a change |



## From a source checkout

To use a change that no release has yet, install from a checkout
([Install from a source checkout](03-install-from-source-checkout.md)):

```bash
cd /path/to/Stackemic
uv run stackemic setup --source .
```

- `cli`, `mcp`, `lsp`: wheels built with `uv build --all-packages`, plus the local `path`
  dependencies of the checkout.
- `devtools`: the build in `packages/apps/devtools`.
- `vscode`: the packaged VSIX of the checkout, or the file that `--vsix PATH` names. A `PATH`
  without a file stops the run with `VSIX not found`.

A missing build shows `blocked` with the build command. Setup reinstalls every built wheel, so
uv does not reuse an older cached build. A component that already has the version of the
checkout shows `keep`: to install changed code of the same version, uninstall it first.

## Terminal colors



| Variable | Effect |
| --- | --- |
| `STACKEMIC_THEME=dark` | Colors for a dark background. This is the default. |
| `STACKEMIC_THEME=light` | Colors for a light background |
| `STACKEMIC_THEME=plain` | The basic terminal colors |
| `COLORFGBG` | Without `STACKEMIC_THEME`, a light background here selects `light` |
| `NO_COLOR` | No color |



Runs without prompts print plain text.

## Limits and failures



| You see | Why | Do this |
| --- | --- | --- |
| `Interactive input is unavailable (...). Pass --yes for automation.` | No person can answer | Pass `--yes` or `--dry-run` |
| `uv: not found on PATH. Install uv: ...` | Setup needs uv for every step | Run the install command in the message |
| `Input ended.` | The input of a prompt closed, for example with Ctrl-D | Run the command again. Nothing changed. |
| `requires Node.js: not found on PATH` | A requirement is missing | Follow the hint under the line, then recheck |
| `installed at ..., but the code command is not on PATH` | VS Code has no `code` command | Run **Shell Command: Install 'code' command in PATH** in the Command Palette |
| `The uv tool directory ... is not on PATH.` | Your shell cannot find the tools | Run `uv tool update-shell` and open a new shell |
| `... is not owned by uv. Setup does not replace it` | Another executable can hide the installed one | Remove it or change `PATH` |
| `claude is running but its executable is not on PATH` | Claude Code owns its file now | Stop it or fix `PATH`, then run `stackemic update` |
| `An entry named ... that Stackemic did not write already exists` | Conflict in an agent | Remove the entry, then run setup again |
| `so no coding agent was configured` | The `mcp` step failed | Read the log, then run setup again |
| `SHA-256 digest mismatch for ...` | The VSIX and its digest differ | Run again, or check the `--vsix` files |
| `cannot read the setup state ...` | The record file is damaged | Repair it. If you delete it, uninstall loses its records. |



## All `stackemic` commands

`stackemic --help` lists the commands, `stackemic <command> --help` shows their options, and
`stackemic --version` prints the release.



| Command | What it does | More |
| --- | --- | --- |
| `setup`, `update`, `uninstall` | Manage the global tools | This page |
| `init` | Create a project | [Install Stackemic](01-install.md) |
| `doctor` | Check the installation | [Install Stackemic](01-install.md) |
| `run` | Serve the application with uvicorn | [Starlette](../08-adapters/01-starlette.md) |
| `cli` | List or run the generated CLI commands | [Typer](../08-adapters/04-typer.md) |
| `mcp` | Serve a generated MCP client, or print the MCP entries of an app | [FastMCP](../08-adapters/03-fastmcp.md) |
| `runtime`, `launch` | Control a runtime, or start an app surface | [Runtime Tools and DevTools](../09-operate/09-runtime-tools.md) |
| `tool` | Install and manage applications | [Adapter output contracts](../10-reference/14-adapter-outputs.md) |
| `trust` | Choose the workspaces whose code the tools may run | [Use developer tools](../06-capabilities/13-developer-tools.md) |
| `migrate` | Write Alembic files, upgrade production, or reset development | [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md) |
| `network` | Manage the peer-to-peer nodes | [Node Network](../06-capabilities/15-node-network.md) |
| `openapi emit` | Write `openapi.json` | |
| `endpoints` | Write `ENDPOINTS.md`, a list of the endpoints | |
| `freeze` | Write `stackemic.freeze.json`, an offline model and endpoint file | |
| `validate` | Compare a database with a freeze file | |
| `router` | `build` a router cache file, or `diff` it with the current routes | |
| `generate` | Write a model file from a name and `name:type` fields | |
| `sync` | Write the runtime artifacts of an app, given as `module:attribute` | |
| `report`, `stats mapper` | Print the runtime mode and mapper counts of this process | |



`openapi emit`, `endpoints`, `freeze`, and `router` import your module:

- `--module` must be importable: a package that your project installs, or a file in the current
  folder with `PYTHONPATH=.`. Without it, you see `ModuleNotFoundError`.
- The module imports `Stack` from `stackemic`, or `--stack-factory` names another object.
- `--models` names the models. Without it, the command finds them in the module.



| Command | Writes | `--base-url` default |
| --- | --- | --- |
| `openapi emit` | `--out`, default `openapi.json` | `/api` |
| `router build` | `--out`, default `router.cache.json` | `/api` |
| `endpoints` | `--output`, default `ENDPOINTS.md`; JSON with `--json` | empty |



`router diff --cache FILE` compares method names. It exits `0` when they match, `2` when a method
is added or removed, and `1` when it cannot read the file.

```python title="app.py"
from stackemic import GET, Stack, StackemicModel

class User(StackemicModel):
    name: str

    @GET
    def greet(self):
        return {"hello": self.name}
```

```bash
PYTHONPATH=. uv run stackemic openapi emit --module app --models User
python -c "import json; print(list(json.load(open('openapi.json'))['paths']))"
```

```text
Wrote openapi.json
['/api/user/greet']
```

## Next step

[Install Stackemic](01-install.md), then [Build your first application: the task tracker](../02-tutorial/01-first-app.md).
