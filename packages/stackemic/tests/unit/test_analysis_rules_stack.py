from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer


def test_route_only_stack_with_base_model_is_valid() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import BaseModel, GET, Stack

class User(Stack(BaseModel)):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/route_only.py"), source)
    assert not any(d.code == "STACKEMIC_STACK_PRIMARY_INVALID" for d in result.diagnostics)


def test_route_only_stack_with_string_primary_is_invalid() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import BaseModel, GET, Stack

class User(Stack(\"BaseModel\")):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/route_only_str.py"), source)
    assert any(d.code == "STACKEMIC_STACK_PRIMARY_INVALID" for d in result.diagnostics)


def test_unknown_stack_primary_is_invalid() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import Stack

class User(Stack(UnknownModel)):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/unknown_stack.py"), source)
    assert any(d.code == "STACKEMIC_STACK_PRIMARY_INVALID" for d in result.diagnostics)


def test_nested_authored_stack_is_warned() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import BaseModel, Stack

class User(Stack(BaseModel)):
    __tablename__ = "users"

class UserAPI(Stack(User)):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/nested_stack.py"), source)
    diagnostics = [d for d in result.diagnostics if d.code == "STACKEMIC_NESTED_STACK_DISCOURAGED"]

    assert len(diagnostics) == 1
    assert diagnostics[0].severity == "warning"
    assert "User" in diagnostics[0].message


def test_model_plugins_argument_is_flagged() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import Stack, BaseModel

class User(Stack(BaseModel, model_plugins=["audit"])):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/model_plugins.py"), source)
    assert any(d.code == "STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED" for d in result.diagnostics)


def test_plugins_with_class_name_is_valid() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import Stack, BaseModel

class AuditPlugin:
    pass

class User(Stack(BaseModel, plugins=[AuditPlugin])):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/plugin_class.py"), source)
    assert not any(d.code.startswith("STACKEMIC_STACK_PLUGIN") for d in result.diagnostics)


def test_plugins_with_constructor_call_is_valid() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import Stack, BaseModel

class AuditPlugin:
    def __init__(self, **kwargs):
        pass

class User(Stack(BaseModel, plugins=[AuditPlugin()])):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/plugin_call.py"), source)
    assert not any(d.code == "STACKEMIC_STACK_PLUGIN_INVALID" for d in result.diagnostics)


def test_plugins_with_string_is_invalid() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    source = """from stackemic import Stack, BaseModel

class User(Stack(BaseModel, plugins=[\"audit\"])):
    pass
"""
    result = analyzer.analyze_source(Path("/tmp/plugin_string.py"), source)
    assert any(d.code == "STACKEMIC_STACK_PLUGIN_INVALID" for d in result.diagnostics)
