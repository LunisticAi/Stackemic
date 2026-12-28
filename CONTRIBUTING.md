# Contribute to Stackemic

Thank you for your help. Bug reports, documentation fixes, and code are all welcome. For a new
feature or a change of a public interface, open an issue first, so that we agree on the design
before you write the code.

## Set up

You need:

- [Git](https://git-scm.com/), GNU Make, and bash.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), Node.js 24.18, and npm 11.5.1. The
  repository pins the runtimes in `.python-version`, `.node-version`, and `.nvmrc`. npm is the only
  JavaScript package manager.
- Rust, installed through [rustup](https://rustup.rs/), and a C compiler with its linker. The sync
  builds the relay in `packages/adapters/fastmcp/relay`. Its `rust-toolchain.toml` pins the Rust
  version.
- Docker, only for the container tests, such as `make test-network-e2e`.

```bash
git clone https://github.com/LunisticAi/Stackemic.git
git clone https://github.com/LunisticAi/setmyvibe.git   # next to Stackemic, until it is on PyPI
cd Stackemic
uv sync --locked --extra dev --extra all
make ensure-typescript-install ensure-typescript-build   # the DevTools and the client tests need these builds
npm --prefix packages/apps/devtools ci
npm --prefix packages/apps/vscode ci
```

Then run one group of tests to check the setup:

```bash
uv run python -m pytest -q --no-cov packages/stackemic/tests/unit/test_endpoint_access.py
```

Contributors normally run only the test files that cover their change. The full maintained suite
is `make test`, and it needs more than the setup above:

- A Redis server. Set `REDIS_URL` to its address, for example `redis://127.0.0.1:6379/0`. The
  Makefile sets `STACKEMIC_REQUIRE_OPTIONAL_TESTS=1`, so a missing `REDIS_URL` fails the Redis cache
  test instead of skipping it.
- Network access on the first run. The transformer smoke test downloads one small model,
  `sentence-transformers/all-MiniLM-L6-v2`, from Hugging Face, then uses the local cache.

## Find your way

| Folder | Content |
| --- | --- |
| `packages/stackemic/` | The core: models, stacks, runtime, databases, command line |
| `packages/adapters/` | One package for each output or backend: Starlette, FastAPI, MCP, CLI, vectors |
| `packages/plugins/` | One package for each plugin: authentication, caching, audit, and others |
| `packages/orbits/` | The packaged Orbits: Git, Commands, Files, Projects |
| `packages/clients/` | The TypeScript client and its TanStack Query plugin |
| `packages/apps/` | DevTools, the VS Code extension, and the Codex plugin |
| `packages/tooling/` | The language server and the developer MCP server |
| `examples/` | Small applications, one for each subject |
| `.docsdoc/templates/` | The source of the documentation in `docs/` |

[ARCHITECTURE.md](ARCHITECTURE.md) explains the runtime and names the module that owns each concern.

## Make a change

1. Create a branch.
2. Write a test that fails without your change.
3. Make the change. Run the tests that cover it.
4. Update the documentation that the change makes wrong.
5. Run the checks below, then open a pull request.

### Checks

```bash
make format             # format the code and sort the imports
make format-check       # check the format
uv run python -m ruff check .
make typecheck
```

| Command | What it runs |
| --- | --- |
| `make test` | The unit and integration tests of this platform, without end-to-end tests and benchmarks |
| `make test-all` | `make test` and the end-to-end tests |
| `make test-benchmarks` | The performance limits |
| `make docs-check` | The links, the samples, and the structure of the documentation |

`make test` runs the complete suite and takes a long time. While you work, run only the files that
cover your change. The TypeScript packages have their own checks:

```bash
(cd packages/clients/typescript && npm run build && npm test && npm run lint)
```

Coverage must stay at or above 80% overall statement coverage and 65% overall branch coverage.
`tools/check_coverage_floor.py` also holds a limit for each package and for critical modules.

### Tests of installed applications

Every test resolves installed applications in its own `STACKEMIC_ISOLATED_RUNTIME_ROOT`, below a
`stackemic-test-runtimes-<uid>` folder in the temporary folder of the system. No test reads or locks
the runtimes of your account. A test that leaves a runtime running fails, and the runtime is
stopped.

- Tests of one module that share a runtime use the `module_application_runtime_root` fixture.
- A test of the account folder calls `use_account_runtime_root(monkeypatch, home)` from
  `tools.test_runtime_isolation`.

### Database migrations

- An application changes its schema with the standard `alembic` commands. Deployments use
  `stackemic migrate upgrade --app module:attribute`.
- A change of a framework table, whose name starts with `_stackemic_`, needs a new revision in
  `packages/stackemic/src/stackemic/databases/migrations/framework/`. The test
  `packages/stackemic/tests/integration/test_framework_migrations.py` checks this rule.
- After a change of a revision, of the migration code, or of a stored test database, run
  `uv run python -m pytest -m migration_lifecycle`.

### Documentation

Do not edit the pages in `docs/user` and `docs/developer`, the files in `.agents/skills`, or
`AGENTS.md`: a tool writes them from `.docsdoc/templates/`. Change the template. The maintainers
write the pages again before a release. The
[documentation guide](docs/developer/03-operations/05-documentation.md) explains the templates.

Keep examples complete: a reader must be able to copy an example, run it, and see the result.

### Repository tree

The repository holds only files of the product. `tools/check_repository_tree.py` refuses plans, work
notes, and tool output. If you add a file or a folder to the root, add its name to that file.

## Write a plugin, an adapter, or an Orbit

You do not need a change in this repository to extend Stackemic: an extension is a normal Python
package. Start with [Author extensions](docs/developer/02-extensions/01-author-extensions.md). Open an
issue if you think that your extension belongs here.

## Open a pull request

Fill in the pull request template. Say what changed, why, and which tests you ran. A maintainer
reviews the pull request, and CI must pass.

By contributing, you agree that your work is published under the
[Mozilla Public License 2.0](LICENSE).

## Get help

- Search the [documentation](docs/README.md) and the existing issues first.
- Open an issue for a bug, a question, or an idea.
- Report a security problem privately, as [SECURITY.md](SECURITY.md) describes.
- The [Code of Conduct](CODE_OF_CONDUCT.md) applies everywhere in the project.

Maintainers release with [Releasing](docs/developer/03-operations/02-releasing.md).
