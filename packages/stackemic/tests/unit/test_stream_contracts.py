from pathlib import Path

import pytest
import stackemic
from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.completions import collect_completions


@pytest.mark.parametrize("verb", ["PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"])
@pytest.mark.parametrize("outer", [True, False])
def test_stream_rejects_unsupported_http_methods(verb, outer):
    def handler(self):
        yield "event"

    http = getattr(stackemic, verb)
    with pytest.raises(TypeError, match="GET.*POST"):
        stackemic.STREAM(http(handler)) if outer else http(stackemic.STREAM(handler))


def analyze(decorators, body, imports="GET, POST, DELETE, STREAM, Stream"):
    source = f"from stackemic import BaseModel, {imports}\nclass Events(BaseModel):\n"
    source += "".join(f"    @{dec}\n" for dec in decorators)
    source += f"    def events(self):\n        {body}\n"
    return ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/stream_contract.py"), source
    )


@pytest.mark.parametrize("decorators", [("STREAM",), ("DELETE", "STREAM"), ("STREAM", "DELETE")])
def test_analyzer_rejects_invalid_stream_transport_without_metadata(decorators):
    result = analyze(decorators, "yield 'event'")
    assert "STACKEMIC_STREAM_HTTP_METHOD_INVALID" in {d.code for d in result.diagnostics}


def test_analyzer_rejects_stream_state_in_nonstream_endpoint():
    result = analyze(("GET",), "return Stream.get('value')")
    assert "STACKEMIC_STREAM_CONTEXT_REQUIRED" in {d.code for d in result.diagnostics}


@pytest.mark.parametrize("verb", ["GET", "POST"])
def test_stream_completions_and_aliases(verb):
    result = analyze(
        (verb, "S"), "yield State.get('value')", f"{verb}, STREAM as S, Stream as State"
    )
    assert not any(d.code.startswith("STACKEMIC_STREAM_") for d in result.diagnostics)
    items = collect_completions(result.document, line=5, character=14)
    assert next(i for i in items if i.label == "STREAM").insert_text == "@STREAM"
    assert "Stream.get" in {i.label for i in items}


def test_stream_state_requires_active_context():
    with pytest.raises(RuntimeError, match="streaming endpoint"):
        stackemic.Stream.get("value")


async def test_stream_state_isolated_across_tasks_and_restored_on_failure():
    import asyncio

    from stackemic.stream.stream import is_streaming_active, stream_context

    async def response(value):
        with stream_context():
            assert stackemic.Stream.state == {}
            stackemic.Stream["value"] = value
            await asyncio.sleep(0)
            assert stackemic.Stream["value"] == value
            with pytest.raises(ValueError), stream_context():
                assert stackemic.Stream.state == {}
                raise ValueError("response failed")
            assert stackemic.Stream["value"] == value
        assert not is_streaming_active()

    await asyncio.gather(response(1), response(2))
    assert not is_streaming_active()


def test_module_alias_stream_contract():
    source = """import stackemic as sk
class Events(sk.BaseModel):
    @sk.DELETE
    @sk.STREAM
    def events(self):
        yield sk.Stream.get('value')
"""
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/stream_alias.py"), source
    )
    codes = {d.code for d in result.diagnostics}
    assert "STACKEMIC_STREAM_HTTP_METHOD_INVALID" in codes
    assert "STACKEMIC_STREAM_CONTEXT_REQUIRED" in codes
