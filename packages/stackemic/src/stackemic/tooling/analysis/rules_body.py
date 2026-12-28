from __future__ import annotations

from .method_kinds import is_context_method
from .types import SourceBodyReference, SourceIndex, SourceMethod, StackemicDiagnostic


def check_endpoint_body_references(facts: SourceIndex) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []
    for model in facts.models:
        for method in model.methods:
            if not is_context_method(method):
                continue
            diagnostics.extend(_method_diagnostics(model.name, method))
    return diagnostics


def _method_diagnostics(model_name: str, method: SourceMethod) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []
    for ref in method.body_references:
        if _is_invalid_self_reference(ref):
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN",
                    message=(
                        f"Method '{method.name}' on model '{model_name}' should use Session proxy instead of '{ref.name}'"
                    ),
                    severity="error",
                    range=ref.range,
                    quick_fix="replace_self_persistence_with_session",
                )
            )
        elif _is_invalid_manual_wiring(ref):
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN",
                    message=(
                        f"Method '{method.name}' on model '{model_name}' should not perform manual session wiring via '{ref.name}'"
                    ),
                    severity="error",
                    range=ref.range,
                    quick_fix=None,
                )
            )
    return diagnostics


def _is_invalid_self_reference(ref: SourceBodyReference) -> bool:
    return ref.kind == "attribute_call" and ref.name in {
        "self.add",
        "self.query",
        "self.commit",
        "self.rollback",
    }


def _is_invalid_manual_wiring(ref: SourceBodyReference) -> bool:
    return ref.kind in {"name", "attribute_call"} and ref.name in {
        "Session.use",
        "create_engine",
        "sessionmaker",
        "sqlite_session_factory",
        "sqlalchemy_session_factory",
    }
