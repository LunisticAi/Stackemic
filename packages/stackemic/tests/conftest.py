import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = ROOT.parents[1]
SRC = ROOT / "src"
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from stackemic.adapters.sdk.documentation import (  # noqa: E402
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
)

from packages.stackemic.tests.artifact_guard import (  # noqa: E402
    ArtifactRoot,
    artifact_failure_message,
    collect_unexpected_artifacts,
)

_ARTIFACT_ROOTS = (
    ArtifactRoot("repository root", REPOSITORY_ROOT),
    ArtifactRoot("Stackemic package root", ROOT),
)


def make_test_documentation_contribution(
    output_name: str, adapter_name: str
) -> AdapterDocumentationContribution:
    """Return an explicit, owner-matched empty document contribution for tests."""

    def project(_context):
        return AdapterDocumentationResult(
            document={
                "version": 1,
                "output_name": output_name,
                "adapter_name": adapter_name,
                "title": f"{adapter_name} test output",
                "description": "Explicit test contribution.",
                "status": "configured",
                "catalog_scope": "managed",
                "packages": [],
                "requirements": [],
                "surfaces": [],
                "entities": [],
            }
        )

    return AdapterDocumentationContribution(project=project)


def pytest_sessionstart(session: pytest.Session) -> None:
    """Stop before tests run when either guarded root is already polluted."""
    del session
    artifacts = collect_unexpected_artifacts(_ARTIFACT_ROOTS)
    if artifacts:
        pytest.exit(
            artifact_failure_message(artifacts, stage="before"),
            returncode=pytest.ExitCode.TESTS_FAILED,
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail after tests run when either guarded root was polluted."""
    del exitstatus
    artifacts = collect_unexpected_artifacts(_ARTIFACT_ROOTS)
    if not artifacts:
        return

    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    message = artifact_failure_message(artifacts, stage="after")
    if reporter is not None:
        reporter.write_line(message)
    session.exitstatus = pytest.ExitCode.TESTS_FAILED


def _is_async_test(item) -> bool:
    return item.get_closest_marker("asyncio") is not None


def _close_current_loop_if_idle() -> None:
    import warnings

    loop = None
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="There is no current event loop",
                category=DeprecationWarning,
            )
            loop = asyncio.get_event_loop()
    except RuntimeError:
        return

    if loop is None or loop.is_closed() or loop.is_running():
        return

    _shutdown_sync_loop(loop)
    loop.close()
    asyncio.set_event_loop(None)


def _shutdown_sync_loop(loop: asyncio.AbstractEventLoop) -> None:
    if loop is None or loop.is_closed():
        return

    try:
        pending = asyncio.all_tasks(loop)
    except RuntimeError:
        pending = set()

    if pending:
        for task in pending:
            task.cancel()
        try:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception:
            pass

    try:
        loop.run_until_complete(loop.shutdown_asyncgens())
    except Exception:
        pass

    try:
        loop.run_until_complete(loop.shutdown_default_executor())
    except AttributeError:
        pass
    except Exception:
        pass


def pytest_runtest_setup(item):
    if _is_async_test(item):
        return

    _close_current_loop_if_idle()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    item._stackemic_sync_loop = loop


def pytest_runtest_teardown(item, nextitem):
    loop = getattr(item, "_stackemic_sync_loop", None)
    if loop is None:
        return
    try:
        _shutdown_sync_loop(loop)
    finally:
        loop.close()
        _close_current_loop_if_idle()
        asyncio.set_event_loop(None)
