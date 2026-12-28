from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]


def _documentation_checker():
    path = ROOT / "tools/check_documentation.py"
    spec = importlib.util.spec_from_file_location("check_documentation", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _docsdoc_checker():
    path = ROOT / "tools/check_docsdoc_sync.py"
    spec = importlib.util.spec_from_file_location("check_docsdoc_sync", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_workflow(path: Path) -> dict:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert isinstance(data, dict)
    return data


def test_docs_match_container_baseline_gating_contract() -> None:
    ci_doc = (ROOT / "docs/developer/03-operations/01-ci.md").read_text(encoding="utf-8")
    release_doc = (ROOT / "docs/developer/03-operations/02-releasing.md").read_text(
        encoding="utf-8"
    )
    normalized_release_doc = " ".join(release_doc.split()).lower()

    release = _load_workflow(ROOT / ".github/workflows/release.yml")

    assert (
        release["jobs"]["container-baseline"]["uses"]
        == "./.github/workflows/container-baseline.yml"
    )
    assert release["jobs"]["materialize"]["needs"] == [
        "reservation",
        "validate",
        "container-baseline",
        "codeql",
        "secret-scanning",
        "dependency-governance",
        "warnings",
        "scorecards",
    ]
    assert release["jobs"]["smoke-python"]["needs"] == ["materialize", "attest"]
    assert release["jobs"]["smoke-sdist"]["needs"] == ["materialize", "attest"]
    assert release["jobs"]["smoke-npm"]["needs"] == ["materialize", "attest"]
    assert release["jobs"]["release-gate"]["needs"] == [
        "smoke-python",
        "smoke-sdist",
        "smoke-npm",
        "vscode-artifacts",
        "attest",
        "attest-vscode",
        "container-publish",
    ]
    assert release["jobs"]["publish-foundation"]["needs"] == ["release-gate"]

    assert "`container-baseline`" in ci_doc
    assert "gates:" in ci_doc
    assert "`materialize` on validation, container baseline" in ci_doc
    assert "`smoke-python`, `smoke-sdist`, and `smoke-npm` on `materialize`" in ci_doc
    assert "`publish-foundation` on `release-gate`" in ci_doc

    assert "container baseline" in release_doc
    assert "original immutable bundle" in release_doc
    assert "yank every published python distribution" in normalized_release_doc
    assert "deprecate the published npm version" in normalized_release_doc
    assert "cut the next patch release" in normalized_release_doc
    assert "release-verify.yml" not in ci_doc
    assert "release-verify.yml" not in release_doc


def test_ci_checks_docs_and_local_gate_checks_docsdoc_generation() -> None:
    workflow = (ROOT / ".github/workflows/reusable-validate.yml").read_text(encoding="utf-8")
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    docsdoc_gate = (ROOT / "tools/check_docsdoc_sync.py").read_text(encoding="utf-8")

    assert "python tools/check_documentation.py" in workflow
    assert "python tools/check_docsdoc_sync.py" in workflow
    assert "python -m py_compile" in workflow
    assert "tools/check_docsdoc_sync.py" in makefile
    assert "$(MAKE) docsdoc-check" in makefile
    assert "git diff --exit-code" in makefile
    assert "subprocess.run" in docsdoc_gate
    assert '"doctor"' in docsdoc_gate
    assert '"--strict"' in docsdoc_gate
    assert '"dispatch"' in docsdoc_gate
    assert '"--dry-run"' in docsdoc_gate
    assert '"--no-dry-run"' in docsdoc_gate
    assert "_render_document" not in docsdoc_gate
    assert "_render_skill" not in docsdoc_gate
    assert 'parser.add_argument("--apply"' in docsdoc_gate


def test_docsdoc_gate_uses_official_dispatch_actions() -> None:
    checker = _docsdoc_checker()
    plan = {
        "code": {"changes": [{"action": "unchanged", "rel_path": "AGENTS.md"}]},
        "docs": {
            "changes": [
                {"action": "create", "rel_path": "docs/new.md"},
                {"action": "update", "rel_path": "docs/existing.md"},
            ]
        },
        "skills": {"changes": [{"action": "remove", "rel_path": ".agents/skills/old/SKILL.md"}]},
    }

    assert checker._material_changes(plan) == [
        "create: docs/new.md",
        "update: docs/existing.md",
        "remove: .agents/skills/old/SKILL.md",
    ]


def test_docsdoc_gate_rejects_unknown_dispatch_actions() -> None:
    checker = _docsdoc_checker()

    with pytest.raises(RuntimeError, match="unsupported dispatch action"):
        checker._material_changes(
            {"skills": {"changes": [{"action": "delete", "rel_path": "legacy"}]}}
        )


def test_docsdoc_gate_reports_every_orphan_directory() -> None:
    checker = _docsdoc_checker()
    findings = [
        {"path": "docs/user/03-guides", "classification": "legacy_route_directory"},
        {"path": "docs/unexpected", "classification": "orphaned_docs_directory"},
    ]
    assert checker._directory_issues({"status": "warning", "findings": findings}) == findings


def test_docsdoc_gate_rejects_unexplained_directory_failure() -> None:
    checker = _docsdoc_checker()
    with pytest.raises(RuntimeError, match="without findings"):
        checker._directory_issues({"status": "error", "findings": []})


def test_docsdoc_gate_applies_official_managed_removal(monkeypatch) -> None:
    checker = _docsdoc_checker()
    monkeypatch.setattr(checker.sys, "argv", ["check_docsdoc_sync.py", "--apply"])
    monkeypatch.setattr(checker, "_run", lambda *_args: {"directories": {"status": "ok"}})
    calls = []

    def dispatch(*, dry_run):
        calls.append(dry_run)
        if len(calls) == 1:
            return {"skills": {"changes": [{"action": "remove", "rel_path": "retired/SKILL.md"}]}}
        return {}

    monkeypatch.setattr(checker, "_dispatch", dispatch)
    assert checker.main() == 0
    assert calls == [True, False, True]


def test_docsdoc_executable_requires_repository_local_bootstrap(tmp_path: Path) -> None:
    checker = _docsdoc_checker()
    checker.ROOT = tmp_path

    with pytest.raises(RuntimeError, match="make docsdoc-bootstrap"):
        checker._docsdoc_python()


def test_docsdoc_executable_ignores_path_fallback(tmp_path: Path, monkeypatch) -> None:
    checker = _docsdoc_checker()
    checker.ROOT = tmp_path
    executable = tmp_path / ".venv-docsdoc/bin/python"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", "/path/with/a/different/docsdoc")

    assert checker._docsdoc_python() == executable


def test_docsdoc_gate_uses_pinned_python_and_repo_local_native_runner(
    tmp_path: Path, monkeypatch
) -> None:
    checker = _docsdoc_checker()
    checker.ROOT = tmp_path
    interpreter = tmp_path / ".venv-docsdoc/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n", encoding="utf-8")
    interpreter.chmod(0o755)
    monkeypatch.setattr(checker, "_require_reference_support", lambda: None)
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(checker.subprocess, "run", run)

    assert checker._run("doctor", "--strict") == {"ok": True}
    assert calls[0][0] == [
        str(interpreter),
        str(tmp_path / "tools/run_docsdoc_local.py"),
        "doctor",
        "--strict",
    ]
    assert calls[0][1]["cwd"] == tmp_path


def test_docsdoc_reference_support_rejects_old_tool(tmp_path: Path, monkeypatch) -> None:
    checker = _docsdoc_checker()
    checker.ROOT = tmp_path
    interpreter = tmp_path / ".venv-docsdoc/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n", encoding="utf-8")
    interpreter.chmod(0o755)
    monkeypatch.setattr(
        checker.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 1, stdout="", stderr="ModuleNotFoundError: docsdoc.contracts.references"
        ),
    )

    with pytest.raises(RuntimeError, match="native reference support"):
        checker._require_reference_support()


def test_docsdoc_gate_rejects_explicit_false_result(tmp_path: Path, monkeypatch) -> None:
    checker = _docsdoc_checker()
    checker.ROOT = tmp_path
    for name in ("python", "docsdoc"):
        executable = tmp_path / ".venv-docsdoc/bin" / name
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o755)
    responses = iter(
        (
            subprocess.CompletedProcess([], 0, stdout="", stderr=""),
            subprocess.CompletedProcess([], 0, stdout='{"ok": false}', stderr=""),
        )
    )
    monkeypatch.setattr(checker.subprocess, "run", lambda *_args, **_kwargs: next(responses))

    with pytest.raises(RuntimeError, match="returned ok:false"):
        checker._run("doctor")


def test_documentation_checker_rejects_missing_references_anchors_and_bad_python(
    tmp_path: Path,
) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    (tmp_path / "target.md").write_text("# Existing heading\n", encoding="utf-8")
    source = tmp_path / "source.md"
    source.write_text(
        "[missing][reference]\n"
        "[bad anchor](target.md#missing-heading)\n"
        "```python\n"
        "not valid python\n"
        "```\n",
        encoding="utf-8",
    )

    failures = checker.check_document(source)

    assert any("missing reference-link definition" in failure for failure in failures)
    assert any("missing link anchor" in failure for failure in failures)
    assert any("invalid Python fence" in failure for failure in failures)


def test_documentation_checker_resolves_skill_links_from_emitted_skill_root(
    tmp_path: Path,
) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    target = tmp_path / "docs/user/06-reference/target.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Target\n", encoding="utf-8")
    source = tmp_path / ".docsdoc/templates/user/03-capabilities/topic.mdx"
    source.parent.mkdir(parents=True)
    source.write_text(
        '<Skill skill="demo" part="body">\n'
        "[valid](../../../docs/user/06-reference/target.md)\n"
        "</Skill>\n",
        encoding="utf-8",
    )

    assert checker.check_document(source) == []


def test_documentation_checker_rejects_missing_skill_link_from_emitted_root(
    tmp_path: Path,
) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    source = tmp_path / ".docsdoc/templates/user/03-capabilities/topic.mdx"
    source.parent.mkdir(parents=True)
    source.write_text(
        '<Skill skill="demo" part="body">\n'
        "[missing](../../../docs/user/06-reference/missing.md)\n"
        "</Skill>\n",
        encoding="utf-8",
    )

    failures = checker.check_document(source)

    assert any("missing link target" in failure for failure in failures)


def test_documentation_checker_resolves_root_template_links_from_emitted_doc(
    tmp_path: Path,
) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    deploy = tmp_path / "deploy/restore_sqlite.py"
    deploy.parent.mkdir(parents=True)
    deploy.write_text("# disposable fixture\n", encoding="utf-8")
    source = tmp_path / ".docsdoc/templates/user/05-operate/topic.mdx"
    source.parent.mkdir(parents=True)
    source.write_text(
        "[restore](../../../deploy/restore_sqlite.py)\n",
        encoding="utf-8",
    )

    assert checker.check_document(source) == []


def test_documentation_checker_excludes_known_historical_execution_checklists(
    tmp_path: Path, monkeypatch
) -> None:
    checker = _documentation_checker()
    docs_root = tmp_path / "docs"
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    monkeypatch.setattr(checker, "ROOT_DOCUMENTS", ())
    monkeypatch.setattr(checker, "DOCUMENT_ROOTS", (docs_root,))

    historical = (
        docs_root / "architecture/v6-execution-checklist.md",
        docs_root / "architecture/v8-execution-checklist.md",
    )
    for path in historical:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("`docs/missing-historical-file.md`\n", encoding="utf-8")

    active = docs_root / "architecture/active-guide.md"
    active.write_text("# Active guide\n", encoding="utf-8")

    files = checker.documentation_files()

    assert all(path not in files for path in historical)
    assert active in files


def test_documentation_checker_rejects_missing_backtick_paths_and_symbols(
    tmp_path: Path,
) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    module = tmp_path / "packages/example.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "class Present:\n    def method(self):\n        return None\n",
        encoding="utf-8",
    )
    source = tmp_path / "source.md"
    source.write_text(
        "`packages/example.py`\n"
        "`packages/example.py::Present.method`\n"
        "`packages/missing.py`\n"
        "`packages/example.py::Present.missing`\n"
        "`stackemic.Session`\n",
        encoding="utf-8",
    )

    failures = checker.check_document(source)

    assert any("missing repository path: packages/missing.py" in failure for failure in failures)
    assert any(
        "missing Python symbol: packages/example.py::Present.missing" in failure
        for failure in failures
    )
    assert not any("Present.method" in failure for failure in failures)
    assert not any("stackemic.Session" in failure for failure in failures)


def test_documentation_checker_executes_curated_python_imports(tmp_path: Path) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    source = tmp_path / "source.md"
    source.write_text(
        "```python docs-check=imports\nimport missing_curated_docs_dependency\nvalue = 1\n```\n",
        encoding="utf-8",
    )

    failures = checker.check_document(source)

    assert any("Python fence imports failed" in failure for failure in failures)


def test_documentation_checker_reads_extras_from_install_distribution(tmp_path: Path) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    distribution = tmp_path / "packages/distributions/stackemic"
    distribution.mkdir(parents=True)
    (distribution / "pyproject.toml").write_text(
        "[project]\n"
        'name = "stackemic"\n'
        "[project.optional-dependencies]\n"
        "all = []\n"
        "starlette = []\n",
        encoding="utf-8",
    )
    (tmp_path / "packages/stackemic").mkdir(parents=True)
    (tmp_path / "packages/stackemic/pyproject.toml").write_text(
        '[project]\nname = "stackemic-core"\n[project.optional-dependencies]\ndev = []\n',
        encoding="utf-8",
    )

    assert checker._declared_stackemic_extras() == {"all", "starlette"}


def test_historical_document_keeps_snapshot_paths_without_current_path_gate(
    tmp_path: Path,
) -> None:
    checker = _documentation_checker()
    checker.ROOT = tmp_path
    source = tmp_path / "historical.md"
    source.write_text(
        "Status: Historical evidence; retained for baseline traceability.\n"
        "`packages/deleted/module.py`\n",
        encoding="utf-8",
    )

    assert checker.check_document(source) == []


def test_documentation_checker_runs_quickstart_runtime_smoke(
    monkeypatch,
) -> None:
    checker = _documentation_checker()
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(checker.subprocess, "run", run)

    assert checker.check_quickstart() == []
    assert commands == [[checker.sys.executable, str(checker.ROOT / "examples/quickstart.py")]]


def test_transport_error_mapping_examples_use_local_application_errors() -> None:
    # The exact error-mapping contract moved to the Reference lane
    # (10-reference/08-error-mapping); the Basics page keeps the narrative and links.
    transport_paths = (
        ROOT / ".docsdoc/templates/user/04-basics/05-transport-context-and-errors.mdx",
        ROOT / "docs/user/04-basics/05-transport-context-and-errors.md",
    )
    error_mapping_paths = (
        ROOT / ".docsdoc/templates/user/10-reference/08-error-mapping.mdx",
        ROOT / "docs/user/10-reference/08-error-mapping.md",
    )

    for path in transport_paths + error_mapping_paths:
        content = path.read_text(encoding="utf-8")
        assert "from rules.errors" not in content

    for path in error_mapping_paths:
        content = path.read_text(encoding="utf-8")
        assert "docs-check=imports" in content
