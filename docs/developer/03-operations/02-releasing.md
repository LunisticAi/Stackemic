# Releasing

One tag publishes every Stackemic Python distribution, four npm packages, VS Code extension files (VSIX), and a container, all at one version. Use this page to check, run, or change that release.

```bash
make release-check                  # local gate: publishes nothing
python tools/check_release_versions.py   # exit 0: all version files agree
```

## Version and tag

DocsDoc sets the version. Release notes live in `docs/changelog/releases`.

```text
branch ──▶ docsdoc maintain: change items
merge  ──▶ docsdoc bump + make release-sync ──▶ version files + release notes on main
release ─▶ tag v<version> on main ──▶ release.yml ──▶ draft release ──▶ registries ──▶ published release
```

- `docsdoc bump` reads the change items and the release tags. It writes the version files of `workflow.version_tracker` in `.docsdoc.json`, and the release notes.
- A version stays open until it has a tag. Several merges can share it.
- On `0.x`, a breaking change gives the next minor version. Each other change gives the next patch version.
- Before the first release tag, the version does not change.

`docsdoc bump` does not write the requirements between the packages, or the versions in `uv.lock`. The packaged agent skills also link to the documentation at the release tag. The merge script runs this command after the bump. Run it yourself after a bump by hand:

```bash
make release-sync
```

## Follow the workflow

The workflow is `.github/workflows/release.yml`. It starts on a `v*.*.*` tag push. A second run for the same tag does not cancel the first:

```text
validate ──▶ reservation: draft GitHub Release from the release notes
 container baseline · CodeQL · secret scan
 dependency governance · warnings · Scorecards
                                        ▼
 materialize ──▶ attest ──▶ smoke tests, VSIX ─────────────────┐
      └────────▶ container-build ──▶ container-publish ─────────┤
                                        release-gate ◀──────────┘
                                             ▼
                         PyPI foundation ▶ core ▶ optional
                                             ▼
                              npm ──▶ public consumers
                                             ▼
                        complete: VSIX, GitHub Release, latest
```

## Cut a release

1. For a minor or major release, check that `make release-sync` updated the bounded internal dependency ranges and `uv.lock`.
2. Tag only when every gate passes: version, lock, metadata, Python, TypeScript, DevTools, VS Code, container, and security. The CI of `main` runs only a part of them. Start `reusable-validate.yml`, `container-baseline.yml`, `warnings.yml`, `codeql.yml`, and `dependency-governance.yml` by hand on that commit.
3. Create the tag `v<version>` on the validated commit of `main`.
4. Watch the run. If it fails, follow [Release recovery](03-release-recovery.md).

`tools/check_release_versions.py` runs in the full validation and again on the tag:



| It compares | Rule |
| --- | --- |
| `version.py`, publishable manifests, npm lockfile roots, `version.txt` | One version |
| Editable entries in `uv.lock` | The same version |
| Internal `stackemic*` requirements | `>=X.Y,<X.(Y+1)` or `==X.Y.Z` |
| Tag name | `v` plus that version |
| Tag release notes | `docs/changelog/releases` holds the file of that version |
| `stackemic-fastmcp-relay` | Excluded: it has its [own release](#native-relay-release) |



## Run the local gate

From the repository root:

```bash
make release-check
```

It needs:

- a clean worktree, with `UV_PROJECT_ENVIRONMENT` unset;
- `uv` 0.13.6 exactly, Node 24 from 24.18, and npm 11 from 11.5.1;
- the Docsdoc environment (`make docsdoc-bootstrap`, once);
- Docker with Compose;
- network access for locked installs and vulnerability databases.



| Target, in order | Runs |
| --- | --- |
| `release-static` | Lock, version, and metadata checks, Ruff, format, typing, import contracts, docs validation, generated-output sync, Actionlint |
| `release-devtools` | TypeScript clients and DevTools: tests, builds, pack contracts |
| `release-python` | `make test-all`: maintained Python and E2E tests |
| `release-packages` | Python builds and `twine check` |
| `release-vscode` | VS Code tests, VSIX packaging and verification |
| `release-container` | Reproducibility, persistence, and recovery smoke |
| `release-security` | Dependency audits, SBOM and license checks, Gitleaks, Trivy |



It never publishes or signs. Cleanup removes only its own Compose volumes.

## Check the artifacts as a consumer

With the built wheels installed, the Python consumer check is:

```bash
python packages/stackemic/tests/e2e/python_wheel_consumer_smoke.py
```

For npm, run `make release-devtools` to build the packages, then install the tarballs in an empty project:

```bash
REPO_ROOT="$(pwd)"
pack() { (cd "$1" && npm pack --ignore-scripts --silent); }
TYPESCRIPT_TARBALL_NAME="$(pack packages/clients/typescript)"
DEVTOOLS_TARBALL_NAME="$(pack packages/apps/devtools)"
WEBMCP_DIR=packages/adapters/webmcp/client/typescript
TANSTACK_DIR=packages/clients/plugins/tanstack
TYPESCRIPT_TARBALL_PATH="$REPO_ROOT/packages/clients/typescript/$TYPESCRIPT_TARBALL_NAME"
DEVTOOLS_TARBALL_PATH="$REPO_ROOT/packages/apps/devtools/$DEVTOOLS_TARBALL_NAME"
WEBMCP_TARBALL_PATH="$REPO_ROOT/$WEBMCP_DIR/$(pack $WEBMCP_DIR)"
TANSTACK_TARBALL_PATH="$REPO_ROOT/$TANSTACK_DIR/$(pack $TANSTACK_DIR)"
CONSUMER_DIR="$(mktemp -d)"
(
  cd "$CONSUMER_DIR"
  npm init -y
  npm install --save-exact react@19.2.5 @tanstack/react-query@5.99.0
  npm install "$TYPESCRIPT_TARBALL_PATH" "$DEVTOOLS_TARBALL_PATH" \
    "$WEBMCP_TARBALL_PATH" "$TANSTACK_TARBALL_PATH"
  npm exec stackemic-devtools -- --help
)
```

## Know what the release contains

Python distributions publish in three stages. Each stage is verified on PyPI before the next one starts.



| Stage | Distributions (30) |
| --- | --- |
| `foundation` | `stackemic-core` |
| `core` | `stackemic-` + `audit`, `auth`, `caching`, `commands`, `events`, `files`, `git`, `idempotency`, `logging`, `middleware`, `projects`, `push`, `ratelimit`, `soft-delete`, `telemetry`, `timestamps` |
| `optional` | `stackemic`, and `stackemic-` + `cli`, `fastapi`, `fastmcp`, `iroh`, `lancedb`, `lsp`, `mcp`, `push-relay`, `sqlite-vectors`, `starlette`, `swagger`, `webmcp` |



Each has one wheel and one sdist, with the exact license bytes and PEP 639 `MPL-2.0` metadata. The release also ships:

- npm: `@lunisticai/stackemic`, `@lunisticai/stackemic-webmcp`, `@lunisticai/stackemic-tanstack`, and
  `@lunisticai/stackemic-devtools`;
- VSIX: Linux x64, Windows x64, Intel and Apple Silicon macOS, for Python 3.11–3.14;
- a container at `ghcr.io/<owner>/<repository>`.

The repository root is not a package.

Each VSIX is built from the bundle's `stackemic-core` and `stackemic-lsp` wheels and holds those two with their dependencies only. CI checks the platform manifest and wheel hashes, installs it offline, and starts the language server.

To add a distribution, update these places:

```text
tools/release_bundle.py          project list and publication stage
tools/check_release_packages.py  package root
tools/check_release_versions.py  version file
.docsdoc.json                    workflow.version_tracker
.github/workflows/release.yml    hand-written install and lock lists
PyPI                             Trusted Publisher
```

## Reserve the bundle once

`materialize` builds every artifact once, into `stackemic-release-v<version>.tar.gz`:

```text
stackemic-release-v<version>.tar.gz
├── Python wheels and sdists          60 files
├── npm tarballs                       4 files
├── release-manifest.json             paths, sizes, SHA-256, stage, version,
│                                     tag, source commit, source epoch
├── release.spdx.json                 SPDX 2.3 component SBOM
└── checksums.sha256
```

`attest` attaches this original immutable bundle and its digest to the draft release. The smoke, VSIX, and publish jobs extract it, so no published package is rebuilt. A rerun reads the release assets first:

```bash
python -m tools.release_bundle reservation-state --archive-count 1 --digest-count 0
```

```text
archive_only
```



| State | Assets on the release | The workflow |
| --- | --- | --- |
| `none` | No archive, no digest | Builds and attaches the bundle |
| `archive_only` | Archive only | Downloads it, rebuilds the digest, verifies identity and attestations, attaches the digest |
| `complete` | One of each | Downloads, verifies, and reuses both |



Every other combination fails. Assets are never overwritten.

## Understand the SBOMs and attestations

The release creates validated component-level SBOMs for every artifact and the container. A missing required dependency fails the release.

- Python and npm: the locked resolved dependency environments plus metadata from the final artifacts.
- VSIX: nested wheels and the production npm graph.
- Container: the normalized Trivy image document.

GitHub attestations sign every subject. Cosign also signs the container.

Every component has an exact version, a versioned purl, and a license conclusion. Trivy and Cosign are checksum-pinned.

[Continuous integration](01-ci.md) lists what the container gate proves.

## Follow the publication



| Jobs | What they prove or do |
| --- | --- |
| `reservation` | Creates the draft release of the tag, after `validate` |
| `smoke-python`, `smoke-sdist`, `smoke-npm` | Wheels install offline on Python 3.11–3.14, sdists build on 3.12, the four tarballs install |
| `vscode-artifacts`, `attest-vscode` | Package, test, and sign the VSIX files |
| `container-build`, `container-publish` | Scan, exercise, push by digest, sign |
| `release-gate` | Waits for all the rows above |
| `publish-*`, `verify-*` | Upload only missing files, then check the public bytes |
| `verify-downstream-*`, `verify-public-lock` | Install from public registries only |
| `complete` | Attaches VSIX files, publishes the draft as latest, moves the `latest` image tag |



Before each publish, the job fetches the tag from `origin` again. The tag and the checked-out `HEAD` must equal the release commit.

`complete` runs under one repository-wide lock. It rejects a version lower than the published latest release, and updates GitHub before the container. A delayed older release cannot move `latest` back.

Public Python consumers ignore user pip configuration and extra indexes, and use `https://pypi.org/simple`. They install `stackemic`, the distributions, and the extras `async`, `fastapi`, `http`, `mcp`, `production`, and `starlette`. The Node consumer also runs `npm audit signatures`.

The lock check requires all 30 Stackemic packages from the public registry at the release version.



| Provenance check | Required value |
| --- | --- |
| Repository, workflow | This repository (current owner and name), `release.yml` |
| Ref, commit | `refs/tags/v<version>`, the release commit |
| PyPI, also | Environment `pypi`, the publish predicate, matching Fulcio (signing certificate) claims |
| npm, also | A SLSA provenance statement |



## Set up the registries once

Both registries use trusted publishing: GitHub proves the workflow identity, and no registry token exists. Only the first release can use a token: see [Publish for the first time](#publish-for-the-first-time).



| Trusted Publisher field | PyPI, each of the 30 projects | npm, each of the four packages |
| --- | --- | --- |
| Owner | Account that owns this repository | Same |
| Repository | `Stackemic` | `Stackemic` |
| Workflow filename | `release.yml` | `release.yml` |
| Environment | `pypi` | `npm` |



The publishing organization must already own the npm packages.

The 30 Python distributions give 60 Python artifacts: one wheel and one source distribution
each. The PyPI projects are:

- `stackemic`
- `stackemic-audit`
- `stackemic-auth`
- `stackemic-caching`
- `stackemic-cli`
- `stackemic-commands`
- `stackemic-core`
- `stackemic-events`
- `stackemic-fastapi`
- `stackemic-fastmcp`
- `stackemic-files`
- `stackemic-git`
- `stackemic-idempotency`
- `stackemic-iroh`
- `stackemic-lancedb`
- `stackemic-logging`
- `stackemic-lsp`
- `stackemic-mcp`
- `stackemic-middleware`
- `stackemic-projects`
- `stackemic-push`
- `stackemic-push-relay`
- `stackemic-ratelimit`
- `stackemic-soft-delete`
- `stackemic-sqlite-vectors`
- `stackemic-starlette`
- `stackemic-swagger`
- `stackemic-telemetry`
- `stackemic-timestamps`
- `stackemic-webmcp`

The npm packages are `@lunisticai/stackemic`, `@lunisticai/stackemic-webmcp`, `@lunisticai/stackemic-tanstack`, and
`@lunisticai/stackemic-devtools`.

`stackemic-fastmcp-relay` is not in this list: it has its own release and its own workflow,
`relay-release.yml`. The MCP adapter needs `stackemic-fastmcp-relay>=2,<3`.

Also create:

- protected GitHub environments `pypi` and `npm`;
- the repository secret `DEPENDENCY_REFRESH_TOKEN` for the scheduled lockfile refresh in `.github/workflows/dependency-refresh.yml`. Give it Contents and Pull requests write access, and no registry or environment access.

## Keep job permissions narrow



| Job | Permissions | Note |
| --- | --- | --- |
| `reservation` | `contents: write` | Runs no project code |
| `materialize` | `contents: read`, `attestations: read` | Checkout sets `persist-credentials: false` |
| `attest` | `contents`, `id-token`, `attestations`, `artifact-metadata`: write | Runs no project code |
| `attest-vscode` | `contents: read`; `id-token`, `attestations`, `artifact-metadata`: write | Runs no project code |
| `container-publish` | `contents: read`; `packages`, `id-token`, `attestations`, `artifact-metadata`: write | Loads the scanned image |
| `publish-*` | `contents: read`, `id-token: write` | `pypi` or `npm` environment |
| `complete` | `contents`, `packages`: write | Publishes the release |



`container-build` masks its per-run smoke token in the log.

## Native relay release

`stackemic-fastmcp-relay` is the Rust program that serves installed stdio MCP sessions. It has its own version line, starting at `1.0.0`, and `.github/workflows/relay-release.yml`. Users need no Rust: they install a prebuilt wheel.

Release it only for a code or resolver contract change:

1. Set one version in `pyproject.toml`, `Cargo.toml`, and `Cargo.lock` under `packages/adapters/fastmcp/relay/`.
2. For a breaking resolver change, raise the major version and the range `>=2,<3` in `packages/adapters/fastmcp/pyproject.toml`, in the same commit.
3. Merge, then push the tag `stackemic-fastmcp-relay-v<version>` on that commit.

Before you push, check the tag (exit 0: the three files agree):

```bash
python tools/check_relay_release.py version --tag stackemic-fastmcp-relay-v2.0.0
```

The workflow then runs:

```text
check: version, cargo fmt, clippy, test
  ├──▶ wheels: one per target ──┐
  └──▶ sdist ───────────────────┴──▶ publish: all files present ──▶ PyPI
```



| Target | Runner | Wheel tag |
| --- | --- | --- |
| `x86_64-unknown-linux-gnu` | `ubuntu-24.04` | `manylinux_2_28_x86_64` |
| `aarch64-unknown-linux-gnu` | `ubuntu-24.04-arm` | `manylinux_2_28_aarch64` |
| `x86_64-unknown-linux-musl` | `ubuntu-24.04` | `musllinux_1_2_x86_64` |
| `aarch64-unknown-linux-musl` | `ubuntu-24.04-arm` | `musllinux_1_2_aarch64` |
| `aarch64-apple-darwin` | `macos-15` | `macosx_*_arm64` |
| `x86_64-apple-darwin` | `macos-15` | `macosx_*_x86_64` |
| `x86_64-pc-windows-msvc` | `windows-2025` | `win_amd64` |
| `aarch64-pc-windows-msvc` | `windows-2025` | `win_arm64` |



Before the first publication, the PyPI project must trust `relay-release.yml` with environment `pypi`. Publish a new relay major version before the Stackemic release that needs it, because the smoke tests resolve it from PyPI.

The adapter's relay requirement has a marker for these platforms: `linux` with `x86_64` or `aarch64`, `darwin` with `arm64` or `x86_64`, `win32` with `AMD64` or `ARM64`. Change it with the targets; `test_relay_dependency_applies_only_where_a_relay_wheel_exists` keeps both lists equal.

## Publish for the first time

Three projects need each other on PyPI. When none of them is there yet, publish them in this order:

1. `stackemic-fastmcp-relay`, with its own tag. `stackemic-fastmcp` needs it.
2. `setmyvibe`, from its own repository. The `stackemic` package needs it through `stackemic-core[setup]`.
3. The Stackemic packages, with the release train. Its smoke tests install from PyPI, so they fail without step 1 or step 2.

`setmyvibe` needs Stackemic packages too, so nobody can install it between steps 2 and 3. Do step 3 soon after step 2.

### Give the first release its tokens

The first upload of 30 new PyPI projects needs a token, because PyPI accepts at most three pending publishers at a time. The four npm packages need one too. The workflow uses a token only for the version that you name, so a later release cannot use it.



| Setting in this GitHub repository | Name | Value |
| --- | --- | --- |
| Repository variable | `FIRST_RELEASE_VERSION` | The version without `v`, such as `0.3.0` |
| Secret of the `pypi` environment | `PYPI_FIRST_RELEASE_TOKEN` | A PyPI token for the whole account |
| Secret of the `npm` environment | `NPM_FIRST_RELEASE_TOKEN` | An npm token that can publish in the `@lunisticai` scope |



1. Add the three settings, then push the tag.
2. PyPI accepts 20 new projects in one hour from one account, so `publish-optional` stops with an error after about 20 projects. Wait one hour, then select **Re-run failed jobs**. The job uploads only the files that are missing.
3. When the release is complete, delete both tokens on PyPI and npm. Then delete the three settings.
4. Add the trusted publisher of each project, with the values in [Set up the registries once](#set-up-the-registries-once).

The files of this one release have no PyPI attestation, because PyPI makes none for a token upload. The workflow shows a warning and skips that check. It still compares each file on PyPI with the release bundle, and the GitHub attestations of the bundle stay.

### Remove the local source

Then remove the local source of `setmyvibe`:

1. Remove its path from `[tool.uv.sources]` in the root `pyproject.toml` and run `uv lock`.
2. Remove each `Get the setmyvibe source` step in `.github/workflows/`, and the second `git clone` line in `CONTRIBUTING.md`. `test_ci_source_checkouts.py` names what is left.

After that, a clone of this repository needs no other repository next to it.

## Follow the operator rules

- Create one tag for each version, on the validated commit of `main`. Never move or delete it.
- Never replace release assets, or publish outside the coordinated workflow.
- Rerun the failed workflow for the same tag. Never bypass a verifier.

If a registry cannot reach the bundle's exact state, stop. Yank every published Python distribution of the version, deprecate the published npm version, and cut the next patch release from a corrected commit. The commands are in [Release recovery](03-release-recovery.md).

## Next steps

A publication stage failed: [Release recovery](03-release-recovery.md).
