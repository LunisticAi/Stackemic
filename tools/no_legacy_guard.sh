#!/usr/bin/env bash
set -euo pipefail

for program in rg python; do
  command -v "$program" >/dev/null 2>&1 || { echo "$program is required"; exit 2; }
done

if rg -n "asyncio\.(iscoroutinefunction|get_event_loop_policy)" \
  packages/stackemic/src packages/stackemic/tests/conftest.py --glob '*.py'; then
  echo "deprecated asyncio introspection or policy usage detected"
  exit 1
fi

if [ -d packages/stackemic/src/stackemic/extras ]; then
  echo "legacy extras package detected"
  exit 1
fi

if rg -n "stackemic\\.plugins\\.base" packages --glob '*.py' --glob '!packages/stackemic/tests/unit/test_no_legacy_plugin_surface.py'; then
  echo "legacy stackemic.plugins.base import detected"
  exit 1
fi

if rg -n "stackemic\\.capabilities|packages/stackemic/src/stackemic/capabilities|stackemic/capabilities" \
  README.md docs examples packages/stackemic/src packages/stackemic/tests packages/adapters \
  --glob '!tools/no_legacy_guard.sh' \
  --glob '!packages/stackemic/tests/unit/test_feature_plugin_boundary.py' \
  --glob '!packages/stackemic/tests/unit/test_no_monolith_regressions.py'; then
  echo "legacy stackemic.capabilities package reference detected"
  exit 1
fi

if rg -n -P "(?m)^\s*(?:from|import)\s+stackemic_(?!lsp\b)[a-z]" packages/adapters packages/plugins packages/stackemic --glob '*.py' --glob '*.md' --glob '*.toml'; then
  echo "legacy underscore package namespace imports detected"
  exit 1
fi

if rg -n "packages/adapters/stackemic-" packages --glob '*.py' --glob '*.toml' --glob '!**/tests/**'; then
  echo "prefixed adapter package directories detected"
  exit 1
fi

if rg -n "packages/plugins/stackemic-" packages --glob '*.py' --glob '*.toml' --glob '!**/tests/**'; then
  echo "prefixed plugin package directories detected"
  exit 1
fi

if rg -n -P "packages/(adapters|plugins)/[^/]+/src/stackemic_[a-z]" packages --glob '*.py' --glob '*.toml' --glob '*.md'; then
  echo "legacy underscore package roots detected"
  exit 1
fi

if rg -n "StackemicAdapter|StackemicInstrumentor" packages --glob '*.py' --glob '*.md'; then
  echo "legacy adapter/plugin alias symbols detected"
  exit 1
fi

if rg -n "class\\s+\\w*(StackemicPlugin|ModelPlugin)\\b" packages/stackemic/src packages/adapters packages/plugins --glob '*.py'; then
  echo "legacy plugin base class declaration detected"
  exit 1
fi

if rg -n "adapter_metadata\\(" packages/stackemic/src packages/adapters/*/src packages/plugins --glob '*.py'; then
  echo "legacy adapter_metadata hook usage detected"
  exit 1
fi

if rg -n "plugin_metadata" packages/stackemic/src packages/adapters/*/src packages/plugins --glob '*.py'; then
  echo "legacy plugin_metadata usage detected"
  exit 1
fi

if rg -n "stackemic.plugins.telemetry" packages/stackemic/src/stackemic --glob '*.py'; then
  echo "core package must not import stackemic.plugins.telemetry"
  exit 1
fi

removed_features_client_pattern='stackemic\.features\.client(?!_)'
if rg -n -P "$removed_features_client_pattern" README.md docs examples packages/stackemic/src packages/stackemic/tests packages/clients/typescript; then
  echo "removed features.client package is still referenced"
  exit 1
fi

legacy_bootstrap_pattern='stackemic\.bootstrap|stackemic/bootstrap'
if rg -n -P "$legacy_bootstrap_pattern" README.md docs examples packages/stackemic/src packages/stackemic/tests \
  --glob '!tools/no_legacy_guard.sh' \
  --glob '!packages/stackemic/tests/unit/test_no_legacy_exports.py' \
  --glob '!packages/stackemic/tests/unit/test_repository_contract.py'; then
  echo "legacy bootstrap namespace detected"
  exit 1
fi

legacy_fields_pattern='stackemic\.fields|packages/stackemic/src/stackemic/fields'
if rg -n -P "$legacy_fields_pattern" README.md docs examples packages/stackemic/src packages/stackemic/tests \
  --glob '!tools/no_legacy_guard.sh' \
  --glob '!packages/stackemic/tests/unit/test_public_api.py' \
  --glob '!packages/stackemic/tests/unit/test_no_legacy_exports.py' \
  --glob '!packages/stackemic/tests/unit/test_repository_contract.py'; then
  echo "legacy fields namespace detected"
  exit 1
fi

if rg -n "mode\": \"auto_apply\"|mode': 'auto_apply'" README.md docs examples packages/stackemic/src packages/stackemic/tests \
  --glob '!tools/no_legacy_guard.sh' \
  --glob '!packages/stackemic/tests/unit/test_runtime_request_timeout_options.py' \
  --glob '!packages/stackemic/tests/unit/test_repository_contract.py'; then
  echo "legacy schema_management auto_apply mode reference detected"
  exit 1
fi

if rg -n "STACKEMIC_MANIFEST" packages/stackemic/src packages/apps/devtools/src packages/clients/typescript/src; then
  echo "legacy env coupling detected (STACKEMIC_MANIFEST)"
  exit 1
fi

if rg -n "projectKey" packages/apps/devtools/src; then
  echo "legacy DevTools projectKey selector detected"
  exit 1
fi

if rg -n "project_key\s*:" packages/clients/typescript/src/plugins/vite.ts; then
  echo "snake-case Vite plugin option detected"
  exit 1
fi

if [ -d packages/stackemic/src/stackemic/plugins/vite ]; then
  echo "legacy plugins/vite package detected"
  exit 1
fi

if rg -n --pcre2 "sqlite_session_factory|sqlalchemy_session_factory|session_factory=(?!None)|get_db\\s*=" \
  README.md docs examples packages/stackemic/src \
  --glob '!packages/stackemic/src/stackemic/adapters/**' \
  --glob '!packages/stackemic/src/stackemic/runtime/**' \
  --glob '!packages/stackemic/src/stackemic/databases/**' \
  --glob '!packages/stackemic/src/stackemic/tooling/analysis/**' \
  --glob '!packages/stackemic/src/stackemic/plugins/**'; then
  echo "legacy database wiring patterns detected"
  exit 1
fi

legacy_stackemic_constructors="$(python - <<'PY'
import pathlib, re

bad = []
for p in sorted(pathlib.Path("packages/stackemic/tests/unit").rglob("*.py")):
    import ast

    tree = ast.parse(p.read_text(encoding="utf-8"))
    if any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Stackemic"
        and any(kw.arg == "session_factory" for kw in node.keywords)
        for node in ast.walk(tree)
    ):
        bad.append(str(p))

if bad:
    for path in sorted(set(bad)):
        print(path)
PY
 2>/dev/null)"

if [ -n "${legacy_stackemic_constructors}" ]; then
  echo "${legacy_stackemic_constructors}"
  echo "legacy Stackemic constructor wiring detected in scoped tests"
  exit 1
fi

if rg -n "testing_session_factory_for" packages/stackemic/tests/unit packages/stackemic/tests/integration packages/stackemic/tests/e2e; then
  echo "legacy testing helper API remains: testing_session_factory_for"
  exit 1
fi

legacy_test_imports="$(python - <<'PY'
from pathlib import Path
import re

BAD_PATTERNS = (
    r"from\s+stackemic\s+import\s+.*\bsqlite_session_factory\b",
    r"from\s+stackemic\s+import\s+.*\bsqlalchemy_session_factory\b",
    r"from\s+stackemic\.bootstrap\s+import\s+.*\bsqlite_session_factory\b",
    r"from\s+stackemic\.bootstrap\s+import\s+.*\bsqlalchemy_session_factory\b",
)

SKIP = {
    "packages/stackemic/tests/unit/test_session_factory.py",
    "packages/stackemic/tests/unit/test_no_legacy_exports.py",
}

bad = []
for path in Path("packages/stackemic/tests").rglob("*.py"):
    rel = path.as_posix()
    if rel in SKIP:
        continue
    text = path.read_text(encoding="utf-8")
    if any(re.search(pattern, text, flags=re.I) for pattern in BAD_PATTERNS):
        bad.append(rel)

for item in bad:
    print(item)
PY
)"

if [ -n "${legacy_test_imports}" ]; then
  echo "${legacy_test_imports}"
  echo "legacy factory imports remain in tests"
  exit 1
fi

plugin_db_warnings="$(python - <<'PY'
from pathlib import Path
import re

bad = []
for path in Path("packages/stackemic/src/stackemic/plugins").rglob("*.md"):
    text = path.read_text(encoding="utf-8")
    for code_block in re.findall(r"```python(.*?)```", text, flags=re.S):
        if "Stackemic(" in code_block and "database=" not in code_block:
            bad.append(str(path))
            break

if bad:
    for item in bad:
        print(item)
PY
)"

if [ -n "${plugin_db_warnings}" ]; then
  echo "${plugin_db_warnings}"
  echo "plugin docs contain Stackemic snippets without database="
  exit 1
fi

if rg -n "stackemic\\.plugins\\.vite" packages/stackemic/src README.md docs; then
  echo "legacy plugins.vite import path detected"
  exit 1
fi

if rg -n "pickProjectByKeyOrManifest|mergeAndDedupeProjects|startProjectWatch" packages/apps/devtools/src; then
  echo "legacy devtools project-selection helpers detected"
  exit 1
fi

if rg -n "compileDevtoolsArtifactsV2|buildEndpointSnippets|resolveSchemaRefs|devtoolsArtifacts.ts|lib/snippets.ts|\bStore\b" packages/apps/devtools/src; then
  echo "legacy DevTools compiler or selectors detected"
  exit 1
fi

if rg -n "/stackemic/artifacts\\?fresh=1|/stackemic/projects\\?fresh=1" packages/apps/devtools/src; then
  echo "legacy DevTools source URL detected in frontend"
  exit 1
fi

if rg -n "defaultSource\\s*=\\s*['\"]/stackemic/(artifacts|projects)" packages/apps/devtools/src/App.tsx; then
  echo "legacy DevTools default source path detected"
  exit 1
fi

if rg -n "stackemic\.project\.json|project-manifest\.json|STACKEMIC_MANIFEST" packages/stackemic/src packages/apps/devtools/src packages/clients/typescript/src; then
  echo "legacy manifest filename reference detected"
  exit 1
fi

if rg -n "stackemic\.project\.json|project-manifest\.json|STACKEMIC_MANIFEST" \
  README.md docs examples packages/clients/typescript/README.md packages/apps/devtools/README.md packages/stackemic/src/stackemic/tooling/README.md; then
  echo "legacy manifest filename reference detected in canonical docs"
  exit 1
fi

if rg -n "from\s+stackemic\.tooling\.commands|import\s+stackemic\.tooling\.commands" packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/export/*.py; then
  echo "feature export modules import tooling.commands"
  exit 1
fi

if [ -d packages/stackemic/src/stackemic/core/method_contract ]; then
  echo "legacy core/method_contract package detected"
  exit 1
fi

if [ -d packages/stackemic/src/stackemic/core/method_state ]; then
  echo "legacy core/method_state package detected"
  exit 1
fi

if [ -d packages/stackemic/src/stackemic/core/modes ]; then
  echo "legacy core/modes package detected"
  exit 1
fi

if rg -n "core\\.method_contract|core\\.method_state|core\\.modes" packages/stackemic/src packages/apps/devtools/src packages/clients/typescript/src; then
  echo "legacy core method package import detected"
  exit 1
fi

if [ -d packages/stackemic/src/stackemic/core/methods/state/impl ]; then
  echo "legacy methods/state impl package detected"
  exit 1
fi

if rg -n "core\\.methods\\.state\\.impl" packages/stackemic/src packages/apps/devtools/src packages/clients/typescript/src; then
  echo "legacy methods/state impl import detected"
  exit 1
fi

if [ -d packages/stackemic/src/stackemic/core/methods/state/mode_runtime ]; then
  echo "legacy methods/state mode_runtime package detected"
  exit 1
fi

if rg -n "core\\.methods\\.state\\.mode_runtime" packages/stackemic/src packages/apps/devtools/src packages/clients/typescript/src; then
  echo "legacy methods/state mode_runtime import detected"
  exit 1
fi

if rg -n "stackemic-gen|doctor --config" docs examples packages/stackemic/src/stackemic/tooling/README.md; then
  echo "legacy CLI alias or project command reference detected"
  exit 1
fi

if rg -n "\"manifest\"|'manifest'|manifest\\s*:" \
  packages/stackemic/src/stackemic/runtime/codegen/catalog/cache.py \
  packages/clients/typescript/src/types.ts \
  packages/clients/typescript/src/cache.ts \
  packages/clients/typescript/src/sync.ts; then
  echo "legacy manifest cache-field reference detected"
  exit 1
fi

for f in \
  packages/stackemic/src/stackemic/core/stacks/stack.py \
  packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/generator.py \
  packages/stackemic/src/stackemic/runtime/devtools/devtools_view.py; do
  if rg -n "def _input_forms_for_mode|def schema_to_type_token|_MODE_VARIANTS\\s*=" "$f"; then
    echo "legacy local method-contract helper detected in $f"
    exit 1
  fi
done
