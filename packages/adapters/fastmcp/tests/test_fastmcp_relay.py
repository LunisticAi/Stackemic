from __future__ import annotations

import json
import queue
import re
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from packages.adapters.fastmcp.tests._relay_harness import (
    APP,
    PROTOCOL,
    RUNTIME_A,
    RUNTIME_B,
    Recorded,
    RelayHarness,
    Reply,
    Target,
    handshake,
    initialize,
    initialize_result,
    json_reply,
    refusing_port,
    resolution,
    resolver_error,
    serve,
    sse_reply,
    standard,
)

_PING = {"jsonrpc": "2.0", "id": 2, "method": "ping"}


@pytest.fixture(autouse=True)
def close_relay_pipes(monkeypatch: pytest.MonkeyPatch):
    harnesses: list[RelayHarness] = []
    start = RelayHarness.__init__

    def tracked(harness: RelayHarness, *args, **kwargs) -> None:
        start(harness, *args, **kwargs)
        harnesses.append(harness)

    monkeypatch.setattr(RelayHarness, "__init__", tracked)
    yield
    for harness in harnesses:
        with harness.process:
            harness.process.kill()
            harness.close()


def _settled_handshake(harness: RelayHarness) -> None:
    """Handshake, then wait until the runtime handled `notifications/initialized`."""

    handshake(harness)
    harness.send({"jsonrpc": "2.0", "id": "settle", "method": "ping"})
    assert harness.receive()["id"] == "settle"


def _refusing(respond, *, after: threading.Event | None = None, status: int = 401):
    """Wrap a runtime double so POSTs get a refusal once `after` is set."""

    def wrapped(request: Recorded) -> Reply:
        if request.method == "POST" and after is not None and after.is_set():
            return status, {"content-type": "application/json"}, b'{"error": "refused"}'
        return respond(request)

    return wrapped


def test_relay_forwards_session_with_runtime_and_session_headers(tmp_path: Path) -> None:
    with serve(standard) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        assert handshake(harness) == initialize_result(0)
        harness.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 1, "result": {"echo": "tools/list"}}
        assert harness.close() == 0

    posts = [request for request in runtime.requests if request.method == "POST"]
    assert [request.body.get("method") for request in posts] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]
    assert posts[0].body["params"]["clientInfo"] == {"name": "claude-code", "version": "2.1"}
    assert "mcp-session-id" not in posts[0].headers
    for request in posts:
        assert request.headers["x-stackemic-runtime-token"] == "runtime-token"
        assert request.headers["authorization"] == "Bearer app"
        assert request.headers["accept"] == "application/json, text/event-stream"
        assert request.headers["content-type"] == "application/json"
    for request in posts[1:]:
        assert request.headers["mcp-session-id"] == "session-1"
        assert request.headers["mcp-protocol-version"] == PROTOCOL
    deletes = [request for request in runtime.requests if request.method == "DELETE"]
    assert [request.headers["mcp-session-id"] for request in deletes] == ["session-1"]
    first_call = harness.resolver_calls()[0]
    assert first_call["argv"][:2] == ["--app", APP]
    assert "--context-stdin" not in first_call["argv"]
    assert first_call["stdin"] is None


def test_relay_names_client_when_initialize_has_no_client_info(tmp_path: Path) -> None:
    with serve(standard) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        harness.send(initialize())
        harness.receive()
        harness.close()

    client_info = runtime.posted()[0]["params"]["clientInfo"]
    assert re.fullmatch(r"stackemic-stdio-[0-9a-f]{32}", client_info["name"])
    assert client_info["version"] == "1"


def test_relay_streams_sse_messages_in_order(tmp_path: Path) -> None:
    progress = {
        "jsonrpc": "2.0",
        "method": "notifications/progress",
        "params": {"progressToken": "p", "progress": 1},
    }

    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            result = {"jsonrpc": "2.0", "id": request.body["id"], "result": {"content": []}}
            return sse_reply(progress, result)
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {}})

        assert harness.receive() == progress
        assert harness.receive()["id"] == 7
        harness.close()


def test_relay_forwards_runtime_initiated_messages_from_session_stream(tmp_path: Path) -> None:
    notification = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    streamed = threading.Event()

    def respond(request: Recorded) -> Reply:
        if request.method == "GET":
            if streamed.is_set():
                return 405, {}, b""
            streamed.set()
            assert request.headers["accept"] == "text/event-stream"
            assert request.headers["mcp-session-id"] == "session-1"
            return sse_reply(notification)
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)

        assert harness.receive() == notification
        harness.close()


def test_relay_returns_client_responses_to_runtime_requests(tmp_path: Path) -> None:
    with serve(standard) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        answer = {"jsonrpc": "2.0", "id": "sampling-1", "result": {"content": "ok"}}
        harness.send(answer)
        harness.send(_PING)
        harness.receive()
        harness.close()

    assert answer in runtime.posted()


def test_relay_replays_handshake_on_restarted_runtime(tmp_path: Path) -> None:
    stopped = threading.Event()
    with (
        serve(_refusing(standard, after=stopped)) as first,
        serve(standard) as second,
    ):
        harness = RelayHarness(
            tmp_path,
            [
                resolution(first.target()),
                resolution(second.target(runtime_id=RUNTIME_B, token="token-b")),
            ],
        )
        handshake(harness)
        harness.send(_PING)
        harness.receive()
        stopped.set()
        harness.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 3, "result": {"echo": "tools/list"}}
        harness.close()

    replayed = second.posted()
    assert [message.get("method") for message in replayed] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]
    assert replayed[0]["id"] == "stackemic-bridge-initialize-1"
    assert replayed[0]["params"]["clientInfo"] == {"name": "claude-code", "version": "2.1"}
    assert all(
        request.headers["x-stackemic-runtime-token"] == "token-b"
        for request in second.requests
        if request.method == "POST"
    )


def test_relay_reopens_session_once_when_runtime_forgets_it(tmp_path: Path) -> None:
    sessions = iter(["session-1", "session-2"])

    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "initialize":
            return json_reply(initialize_result(request.body["id"]), session=next(sessions))
        if request.method == "POST" and request.headers.get("mcp-session-id") == "session-1":
            if request.body.get("method") == "tools/list":
                return 404, {"content-type": "application/json"}, b"{}"
        return standard(request)

    with serve(respond) as runtime:
        target = runtime.target()
        harness = RelayHarness(tmp_path, [resolution(target), resolution(target)])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 4, "result": {"echo": "tools/list"}}
        harness.close()

    retried = [
        request
        for request in runtime.requests
        if request.method == "POST" and request.body.get("method") == "tools/list"
    ]
    assert [request.headers["mcp-session-id"] for request in retried] == [
        "session-1",
        "session-2",
    ]


def test_relay_answers_runtime_resolution_failure_as_jsonrpc_error(tmp_path: Path) -> None:
    stopped = threading.Event()
    with serve(_refusing(standard, after=stopped)) as runtime:
        harness = RelayHarness(
            tmp_path, [resolution(runtime.target()), resolver_error("runtime gone")]
        )
        _settled_handshake(harness)
        stopped.set()
        harness.send({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})

        response = harness.receive()
        assert response["id"] == 9
        assert response["error"]["code"] == -32603
        assert response["error"]["message"] == "runtime gone"
        assert harness.close() == 0


def test_relay_answers_http_failure_as_jsonrpc_error(tmp_path: Path) -> None:
    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            return 500, {"content-type": "text/plain"}, b"boom"
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 5, "method": "tools/call"})

        response = harness.receive()
        harness.close()

    assert response == {
        "jsonrpc": "2.0",
        "id": 5,
        "error": {"code": -32603, "message": "Application runtime returned HTTP 500."},
    }


def test_relay_forwards_runtime_jsonrpc_error_body(tmp_path: Path) -> None:
    error = {"jsonrpc": "2.0", "id": 6, "error": {"code": -32602, "message": "Invalid params"}}

    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            return 400, {"content-type": "application/json"}, json.dumps(error).encode()
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 6, "method": "tools/call"})

        assert harness.receive() == error
        harness.close()


def test_relay_answers_unreachable_runtime_as_jsonrpc_error(tmp_path: Path) -> None:
    port = refusing_port()
    dead = Target(
        url=f"http://127.0.0.1:{port}/_stackemic/runtime/mcp/users",
        runtime_id=RUNTIME_A,
        headers={},
    )
    harness = RelayHarness(tmp_path, [resolution(dead), resolution(dead)])
    harness.send(initialize(request_id=1))

    response = harness.receive()
    assert response["id"] == 1
    assert response["error"]["code"] == -32603
    harness.close()
    assert len(harness.resolver_calls()) == 2


def test_relay_rejects_invalid_json_with_parse_error(tmp_path: Path) -> None:
    with serve(standard) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        harness.send(b"{not json")

        assert harness.receive() == {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": "Parse error"},
        }
        harness.close()
    assert runtime.requests == []


def test_relay_answers_requests_already_forwarded_when_stdin_closes(tmp_path: Path) -> None:
    release = threading.Event()

    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            release.wait(5)
            return json_reply({"jsonrpc": "2.0", "id": request.body["id"], "result": {}})
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 8, "method": "tools/call"})
        time.sleep(0.2)
        harness.close_stdin()
        release.set()

        assert harness.receive() == {"jsonrpc": "2.0", "id": 8, "result": {}}
        assert harness.wait() == 0

    assert [request.method for request in runtime.requests][-1] == "DELETE"


def test_relay_rejects_non_http_runtime_endpoint(tmp_path: Path) -> None:
    target = Target(url="https://127.0.0.1:1/mcp", runtime_id=RUNTIME_A, headers={})
    harness = RelayHarness(tmp_path, [resolution(target)])
    harness.send(initialize(request_id=1))

    assert "loopback http URL" in harness.receive()["error"]["message"]
    harness.close()
    assert len(harness.resolver_calls()) == 1


def test_relay_keeps_session_stream_open_across_requests(tmp_path: Path) -> None:
    notification = {"jsonrpc": "2.0", "method": "notifications/resources/list_changed"}
    requests_done = threading.Event()
    streams: list[str] = []

    def respond(request: Recorded) -> Reply:
        if request.method == "GET":
            streams.append(request.headers["mcp-session-id"])
            requests_done.wait(5)
            return sse_reply(notification)
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        for request_id in (1, 2, 3):
            harness.send({"jsonrpc": "2.0", "id": request_id, "method": "ping"})
            assert harness.receive()["id"] == request_id
        requests_done.set()

        assert harness.receive() == notification
        harness.close()

    assert streams[0] == "session-1"
    assert len(harness.resolver_calls()) == 1


def test_relay_resends_once_when_runtime_refused_connection(tmp_path: Path) -> None:
    with serve(standard) as restarted:
        with serve(standard) as stopped:
            harness = RelayHarness(
                tmp_path,
                [
                    resolution(stopped.target()),
                    resolution(restarted.target(runtime_id=RUNTIME_B)),
                ],
            )
            _settled_handshake(harness)
        # The runtime stopped after the first session: its port now refuses connections.
        harness.send({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 5, "result": {"echo": "tools/list"}}
        harness.close()

    assert [message.get("method") for message in restarted.posted()] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]


def test_relay_announces_tool_list_change_after_replay_to_new_artifact(tmp_path: Path) -> None:
    stopped = threading.Event()
    with (
        serve(_refusing(standard, after=stopped, status=409)) as first,
        serve(standard) as second,
    ):
        harness = RelayHarness(
            tmp_path,
            [
                resolution(first.target()),
                resolution(
                    replace(
                        second.target(runtime_id=RUNTIME_B, token="token-b"),
                        artifact_identity="artifact-b",
                    )
                ),
            ],
        )
        handshake(harness)
        harness.send(_PING)
        harness.receive()
        stopped.set()
        harness.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})

        assert harness.receive() == {
            "jsonrpc": "2.0",
            "method": "notifications/tools/list_changed",
        }
        assert harness.receive() == {"jsonrpc": "2.0", "id": 3, "result": {"echo": "tools/list"}}
        harness.close()

    assert [message.get("method") for message in second.posted()] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]


_INTERRUPTED = {
    "code": -32603,
    "message": (
        "The application runtime stopped before it answered this request. Retry the request."
    ),
    "data": {"code": "application_runtime_request_interrupted", "retryable": True},
}


def test_relay_answers_a_request_whose_stream_ended_without_its_response(tmp_path: Path) -> None:
    progress = {
        "jsonrpc": "2.0",
        "method": "notifications/progress",
        "params": {"progressToken": "p", "progress": 1},
    }

    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            # A replaced runtime ends the stream before the tool returns.
            return sse_reply(progress)
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {}})

        assert harness.receive() == progress
        assert harness.receive() == {"jsonrpc": "2.0", "id": 8, "error": _INTERRUPTED}
        harness.close()


def test_relay_answers_a_request_whose_connection_broke_during_the_stream(tmp_path: Path) -> None:
    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            # The declared length promises more than the closed connection delivers.
            return 200, {"content-type": "text/event-stream", "x-truncate": "1"}, b"event: m"
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {}})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 9, "error": _INTERRUPTED}
        harness.close()


def test_relay_answers_a_stopping_runtime_with_its_retryable_error(tmp_path: Path) -> None:
    stopping = {
        "code": "application_runtime_stopping",
        "error": "The application runtime stopped before this request ended; retry it.",
        "retryable": True,
    }

    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            return 503, {"content-type": "application/json"}, json.dumps(stopping).encode()
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {}})

        response = harness.receive()
        harness.close()

    assert response == {
        "jsonrpc": "2.0",
        "id": 10,
        "error": {
            "code": -32603,
            "message": stopping["error"],
            "data": {"code": "application_runtime_stopping", "retryable": True},
        },
    }


def test_relay_answers_only_the_requests_of_a_batch_that_the_runtime_left_open(
    tmp_path: Path,
) -> None:
    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and isinstance(request.body, list):
            first = {"jsonrpc": "2.0", "id": 11, "result": {"content": []}}
            return sse_reply(first)
        return standard(request)

    batch = [
        {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {}},
        {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {}},
    ]
    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send(batch)

        assert harness.receive()["id"] == 11
        assert harness.receive() == {"jsonrpc": "2.0", "id": 12, "error": _INTERRUPTED}
        with pytest.raises(queue.Empty):
            harness.receive(timeout=0.5)
        harness.close()


def test_relay_answers_a_request_whose_stream_broke_inside_a_message(tmp_path: Path) -> None:
    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and request.body.get("method") == "tools/call":
            return 200, {"content-type": "text/event-stream"}, b'event: message\ndata: {"jsonr'
        return standard(request)

    with serve(respond) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {}})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 13, "error": _INTERRUPTED}
        with pytest.raises(queue.Empty):
            harness.receive(timeout=0.5)
        harness.close()


# Behaviour of the relay that the Python bridge did not have ---------------------------------


def test_relay_exits_with_resolver_error_at_startup(tmp_path: Path) -> None:
    harness = RelayHarness(tmp_path, [resolver_error("MCP server 'users' is not exposed.")])

    assert harness.wait() == 1
    assert harness.stderr.endswith(b"Error: MCP server 'users' is not exposed.\n")
    with pytest.raises(queue.Empty):
        harness.receive(timeout=0.2)


@pytest.mark.parametrize("status", [401, 409])
def test_relay_refreshes_once_on_401_and_409(tmp_path: Path, status: int) -> None:
    stopped = threading.Event()
    with (
        serve(_refusing(standard, after=stopped, status=status)) as first,
        serve(standard) as second,
    ):
        harness = RelayHarness(
            tmp_path,
            [
                resolution(first.target()),
                resolution(second.target(runtime_id=RUNTIME_B, token="token-b")),
            ],
        )
        _settled_handshake(harness)
        stopped.set()
        harness.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 3, "result": {"echo": "tools/list"}}
        harness.close()

    assert len(harness.resolver_calls()) == 2
    methods = [message.get("method") for message in second.posted()]
    assert methods == ["initialize", "notifications/initialized", "tools/list"]


def test_relay_sends_context_to_refresh_on_stdin_only(tmp_path: Path) -> None:
    context = {"headers": {"authorization": "Bearer app"}, "request_id": "r1"}
    stopped = threading.Event()
    with serve(_refusing(standard, after=stopped)) as first, serve(standard) as second:
        harness = RelayHarness(
            tmp_path,
            [
                resolution(first.target(), context=context),
                resolution(second.target(runtime_id=RUNTIME_B), context=context),
            ],
        )
        _settled_handshake(harness)
        stopped.set()
        harness.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        harness.receive()
        harness.close()

    calls = harness.resolver_calls()
    assert len(calls) == 2
    assert calls[0]["stdin"] is None
    assert calls[1]["argv"] == [
        "--app",
        APP,
        "--server",
        "users",
        "--expect-auth-contract",
        "application-context",
        "--context-stdin",
    ]
    assert json.loads(calls[1]["stdin"]) == context
    for call in calls:
        assert "Bearer app" not in " ".join(call["argv"])
        assert "runtime-token" not in " ".join(call["argv"])
    assert b"Bearer app" not in harness.stderr
    assert b"runtime-token" not in harness.stderr


def test_relay_refreshes_once_for_concurrent_refusals(tmp_path: Path) -> None:
    barrier = threading.Barrier(2)
    refuse = threading.Event()

    def respond(request: Recorded) -> Reply:
        if request.method == "POST" and refuse.is_set():
            if request.body.get("method") == "tools/list":
                barrier.wait(5)
                return 401, {"content-type": "application/json"}, b'{"error": "refused"}'
        return standard(request)

    with serve(respond) as first, serve(standard) as second:
        harness = RelayHarness(
            tmp_path,
            [
                resolution(first.target()),
                resolution(second.target(runtime_id=RUNTIME_B, token="token-b")),
            ],
        )
        _settled_handshake(harness)
        refuse.set()
        harness.send({"jsonrpc": "2.0", "id": 21, "method": "tools/list"})
        harness.send({"jsonrpc": "2.0", "id": 22, "method": "tools/list"})

        assert {harness.receive()["id"], harness.receive()["id"]} == {21, 22}
        harness.close()

    assert len(harness.resolver_calls()) == 2
    methods = [message.get("method") for message in second.posted()]
    assert methods.count("initialize") == 1
    assert methods.count("tools/list") == 2


def test_relay_ignores_environment_proxies(tmp_path: Path) -> None:
    proxy = f"http://127.0.0.1:{refusing_port()}"
    with serve(standard) as runtime:
        harness = RelayHarness(
            tmp_path,
            [resolution(runtime.target())],
            env={"HTTP_PROXY": proxy, "http_proxy": proxy, "ALL_PROXY": proxy},
        )
        assert handshake(harness) == initialize_result(0)
        harness.send(_PING)
        assert harness.receive()["id"] == 2
        assert harness.close() == 0
