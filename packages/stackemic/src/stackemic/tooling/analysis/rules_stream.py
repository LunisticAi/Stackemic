"""Source-only checks for authored streaming transport and state."""

from .source_types import SourceIndex
from .types import StackemicDiagnostic


def check_stream_contracts(source: SourceIndex) -> list[StackemicDiagnostic]:
    diagnostics = []
    for model in source.models:
        for method in model.methods:
            names = {decorator.name.upper() for decorator in method.decorators}
            streams = [decorator for decorator in method.decorators if decorator.name == "STREAM"]
            valid = (
                bool(streams)
                and bool(names & {"GET", "POST"})
                and not names
                & {
                    "PUT",
                    "PATCH",
                    "DELETE",
                    "OPTIONS",
                    "TRACE",
                    "WATCH",
                    "JOB",
                    "NETWORK",
                }
            )
            for decorator in streams:
                if not valid:
                    diagnostics.append(
                        StackemicDiagnostic(
                            code="STACKEMIC_STREAM_HTTP_METHOD_INVALID",
                            message="@STREAM requires @GET or @POST, in either decorator order.",
                            severity="error",
                            range=decorator.range or method.range,
                        )
                    )
            for reference in method.body_references:
                if reference.name == "Stream" and not valid:
                    diagnostics.append(
                        StackemicDiagnostic(
                            code="STACKEMIC_STREAM_CONTEXT_REQUIRED",
                            message="Use Stream state inside a @STREAM endpoint with @GET or @POST.",
                            severity="error",
                            range=reference.range,
                        )
                    )
    return diagnostics
