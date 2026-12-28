from __future__ import annotations

from pathlib import Path

from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_stack import check_stack_calls
from stackemic.tooling.analysis.source_index import index_source

SOURCE = """\
from stackemic import BaseModel, Model, Stack
from stackemic.plugins.timestamp import Timestamps

class User(Model):
    name: str

class Authored(Stack(BaseModel)):
    __tablename__ = "authored"

class Audit:
    name = "audit"

class StackPrimary(Stack(User)):
    pass

class NestedStack(Stack(Authored)):
    pass

class StackBad(Stack("x", plugins=[Timestamps])):
    pass
"""


def _analysis() -> object:
    return reconcile_source_metadata(index_source(Path("/tmp/stack.py"), SOURCE), None)


def test_stack_rules() -> None:
    codes = {d.code for d in check_stack_calls(_analysis())}
    assert "STACKEMIC_STACK_PRIMARY_INVALID" in codes
    assert "STACKEMIC_STACK_PLUGIN_INVALID" not in codes


def test_stack_rules_warn_when_stack_wraps_authored_stack_class() -> None:
    diagnostics = check_stack_calls(_analysis())
    nested = [d for d in diagnostics if d.code == "STACKEMIC_NESTED_STACK_DISCOURAGED"]

    assert len(nested) == 1
    assert nested[0].severity == "warning"
    assert "Authored" in nested[0].message
