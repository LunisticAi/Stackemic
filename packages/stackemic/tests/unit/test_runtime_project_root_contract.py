from __future__ import annotations

from pathlib import Path

from stackemic import BaseModel, Stack, Stackemic
from stackemic.runtime.internal import identity as runtime_identity_module
from stackemic.tooling.testing.helpers import testing_database_for


class Item(Stack(BaseModel)):
    __tablename__ = "runtime_project_root_contract_items"

    def list(self):
        return []


def test_runtime_project_root_is_inferred_for_runtime_registration(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    app = Stackemic(
        "runtime-project-root-inferred",
        stacks=[Item],
        database=testing_database_for([Item]),
        runtime_tools="dev",
    )

    assert app.project_root is not None
    assert app.runtime_project_ref is not None
    assert app.runtime_project_ref.project_root == app.project_root


def test_runtime_project_root_explicit_override_keeps_precedence(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    explicit_root = tmp_path / "explicit"
    explicit_root.mkdir(parents=True, exist_ok=True)

    app = Stackemic(
        "runtime-project-root-explicit",
        stacks=[Item],
        database=testing_database_for([Item]),
        runtime_tools="dev",
        project_root=explicit_root,
    )

    assert app.project_root == explicit_root.resolve()
    assert app.runtime_project_ref is not None
    assert app.runtime_project_ref.project_root == explicit_root.resolve()


def test_runtime_project_root_skips_framework_callstack_frames(tmp_path, monkeypatch):
    framework_root = tmp_path / "framework"
    app_root = tmp_path / "app"
    framework_file = framework_root / "stackemic/runtime/stackemic.py"
    app_file = app_root / "src/main.py"
    framework_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.parent.mkdir(parents=True, exist_ok=True)
    (framework_root / "pyproject.toml").write_text("", encoding="utf-8")
    (app_root / "pyproject.toml").write_text("", encoding="utf-8")
    framework_file.write_text("# framework", encoding="utf-8")
    app_file.write_text("# app", encoding="utf-8")

    class _FrameInfo:
        def __init__(self, filename: Path):
            self.filename = str(filename)

    monkeypatch.setattr(
        runtime_identity_module, "_FRAMEWORK_PACKAGE_ROOT", framework_root.resolve()
    )
    monkeypatch.setattr(
        runtime_identity_module.inspect,
        "stack",
        lambda: [None, None, _FrameInfo(framework_file), _FrameInfo(app_file)],
    )

    resolved = runtime_identity_module.resolve_runtime_project_root(None, stacks=())

    assert resolved == app_root.resolve()


def test_runtime_project_root_never_comes_from_the_launcher(tmp_path, monkeypatch):
    app_file = tmp_path / "app/app.py"
    launcher_file = tmp_path / "launcher/server.py"
    for file in (app_file, launcher_file):
        file.parent.mkdir(parents=True)
        file.write_text("", encoding="utf-8")
    (launcher_file.parent / "pyproject.toml").write_text("", encoding="utf-8")

    class _FrameInfo:
        def __init__(self, filename: Path):
            self.filename = str(filename)

    monkeypatch.chdir(app_file.parent)
    monkeypatch.setattr(
        runtime_identity_module.inspect,
        "stack",
        lambda: [None, None, _FrameInfo(app_file), _FrameInfo(launcher_file)],
    )

    resolved = runtime_identity_module.resolve_runtime_project_root(None, stacks=())

    assert resolved == app_file.parent.resolve()


def test_runtime_project_root_skips_every_stackemic_module():
    package_root = runtime_identity_module._FRAMEWORK_PACKAGE_ROOT

    assert package_root.name == "stackemic"
    assert runtime_identity_module._is_framework_path(package_root / "tooling/cli.py")


def test_runtime_project_root_uses_common_marker_for_multiple_stack_roots(tmp_path, monkeypatch):
    monorepo_root = tmp_path / "monorepo"
    stack_a_file = monorepo_root / "service-a/models.py"
    stack_b_file = monorepo_root / "service-b/models.py"
    stack_a_file.parent.mkdir(parents=True, exist_ok=True)
    stack_b_file.parent.mkdir(parents=True, exist_ok=True)
    (monorepo_root / "pyproject.toml").write_text("", encoding="utf-8")
    (stack_a_file.parent / "pyproject.toml").write_text("", encoding="utf-8")
    (stack_b_file.parent / "pyproject.toml").write_text("", encoding="utf-8")
    stack_a_file.write_text("# stack a", encoding="utf-8")
    stack_b_file.write_text("# stack b", encoding="utf-8")

    monkeypatch.setattr(runtime_identity_module, "_stack_callsite_files", lambda: iter(()))
    monkeypatch.setattr(
        runtime_identity_module,
        "_stack_module_files",
        lambda stacks: iter((stack_a_file, stack_b_file)),
    )

    resolved = runtime_identity_module.resolve_runtime_project_root(None, stacks=(Item,))

    assert resolved == monorepo_root.resolve()


def test_runtime_project_root_ignores_stacks_that_the_framework_creates(tmp_path, monkeypatch):
    class Note(BaseModel):
        __tablename__ = "runtime_project_root_contract_notes"

    monkeypatch.setattr(runtime_identity_module, "_infer_project_root_from_callstack", lambda: None)
    monkeypatch.chdir(tmp_path)

    root = runtime_identity_module.resolve_runtime_project_root(None, stacks=[Stack(Note)])

    assert root == tmp_path.resolve()
