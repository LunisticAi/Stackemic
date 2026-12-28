"""Cold-start and warm-reuse benchmark for the installed application runtime."""

from __future__ import annotations

import os
import statistics
import sys
import tempfile
import threading
import time
from importlib import import_module
from pathlib import Path

from stackemic.runtime.application_service import ApplicationRuntimeClient
from stackemic.tooling.testing import isolated_application_runtime


def _measure(call, *, repetitions: int = 100) -> list[float]:
    samples: list[float] = []
    for _ in range(repetitions):
        started = time.perf_counter()
        call()
        samples.append((time.perf_counter() - started) * 1000)
    return samples


def _percentile_95(samples: list[float]) -> float:
    return statistics.quantiles(samples, n=20)[18]


def main() -> None:
    repository_root = Path(__file__).parents[4]
    sys.path.insert(0, str(repository_root))
    fixture = import_module(
        "packages.stackemic.tests.integration.test_application_runtime_singleton"
    )

    with tempfile.TemporaryDirectory() as raw_root, isolated_application_runtime():
        root = Path(raw_root)
        count_file, env, app_name = fixture._install_fixture_distribution(root)
        sys.path.insert(0, str(root))
        os.environ.update(
            {
                key: value
                for key, value in env.items()
                if key.startswith("STACKEMIC_") or key == "PYTHONPATH"
            }
        )
        workspaces = (root / "workspace-one", root / "workspace-two")
        for workspace in workspaces:
            workspace.mkdir()
        clients = tuple(
            ApplicationRuntimeClient(
                app_name=app_name,
                workspace=workspace,
            )
            for workspace in workspaces
        )

        started = time.perf_counter()
        ready = clients[0].ensure_running()
        cold_start_ms = (time.perf_counter() - started) * 1000
        _assert_same_runtime(clients[1].ensure_running(), ready)
        cursor = 0

        def alternating_client() -> tuple[ApplicationRuntimeClient, Path]:
            nonlocal cursor
            index = cursor % len(clients)
            cursor += 1
            return clients[index], workspaces[index]

        def warm_ensure_call() -> None:
            client, _workspace = alternating_client()
            _assert_same_runtime(client.ensure_running(), ready)

        def warm_cli_call() -> None:
            client, workspace = alternating_client()
            result = client.invoke_cli(["status"])
            _assert_cli_success(result.exit_code)
            assert f"workspace={workspace.resolve()}" in result.stdout

        def warm_mcp_target_call() -> None:
            client, _workspace = alternating_client()
            targets = client.mcp_runtime_targets()
            assert tuple(targets) == ("default",)
            assert targets["default"].runtime_id == ready["runtime_id"]

        warm_ensure = _measure(warm_ensure_call)
        warm_mcp_target = _measure(warm_mcp_target_call)
        warm_cli = _measure(warm_cli_call)
        blocked_entered = root / "benchmark-blocked-entered"
        blocked_release = root / "benchmark-blocked-release"
        blocked_results = []
        blocked_failures: list[BaseException] = []

        def invoke_blocked() -> None:
            try:
                blocked_results.append(
                    clients[0].invoke_cli(["block", str(blocked_entered), str(blocked_release)])
                )
            except BaseException as exc:
                blocked_failures.append(exc)

        blocked_thread = threading.Thread(target=invoke_blocked)
        blocked_thread.start()
        try:
            deadline = time.monotonic() + 5
            while not blocked_entered.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert blocked_entered.exists()
            warm_cli_under_load = _measure(
                lambda: _assert_cli_success(clients[1].invoke_cli(["status"]).exit_code)
            )
        finally:
            blocked_release.write_text("release", encoding="utf-8")
            blocked_thread.join(timeout=5)
        assert not blocked_thread.is_alive()
        assert blocked_failures == []
        assert len(blocked_results) == 1
        _assert_cli_success(blocked_results[0].exit_code)
        factory_constructions = len(count_file.read_text(encoding="utf-8").splitlines())
        assert factory_constructions == 1

        fixture._cleanup_runtime(clients[0])

    print("cross_workspace_runtime_reused=true")
    print(f"factory_constructions={factory_constructions}")
    print(f"cold_start_ms={cold_start_ms:.3f}")
    print(f"warm_ensure_median_ms={statistics.median(warm_ensure):.3f}")
    print(f"warm_ensure_p95_ms={_percentile_95(warm_ensure):.3f}")
    print(f"warm_mcp_target_median_ms={statistics.median(warm_mcp_target):.3f}")
    print(f"warm_mcp_target_p95_ms={_percentile_95(warm_mcp_target):.3f}")
    print(f"warm_cli_median_ms={statistics.median(warm_cli):.3f}")
    print(f"warm_cli_p95_ms={_percentile_95(warm_cli):.3f}")
    print(
        "warm_cli_under_other_workspace_load_median_ms="
        f"{statistics.median(warm_cli_under_load):.3f}"
    )
    print(f"warm_cli_under_other_workspace_load_p95_ms={_percentile_95(warm_cli_under_load):.3f}")


def _assert_same_runtime(current: dict[str, object], expected: dict[str, object]) -> None:
    assert current["runtime_id"] == expected["runtime_id"]


def _assert_cli_success(exit_code: int) -> None:
    assert exit_code == 0


if __name__ == "__main__":
    main()
