"""Commands run in one workspace, under one policy, and never outlive their caller."""

from __future__ import annotations

import asyncio
import os
import sys
import time
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.errors import ExecutionCancelledError
from stackemic.orbits.commands import (
    CommandClient,
    CommandFailedError,
    CommandNotFoundError,
    CommandOutputLimitError,
    CommandPolicy,
    CommandPolicyError,
    CommandPolicyWarning,
    Commands,
    CommandTimeoutError,
    SyncCommandClient,
)

ALLOW = CommandPolicy(inline_scripts="allow")
STRICT = CommandPolicy(inline_scripts="refuse")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX processes")


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


@pytest.fixture
def client(tmp_path: Path) -> SyncCommandClient:
    return SyncCommandClient(tmp_path, policy=ALLOW)


def test_run_returns_the_exit_code_and_both_outputs(client: SyncCommandClient) -> None:
    result = client.run(python("import sys; print('out'); print('err', file=sys.stderr); exit(3)"))

    assert (result.ok, result.exit_code) == (False, 3)
    assert (result.stdout, result.stderr) == ("out\n", "err\n")


def test_run_works_in_the_workspace_or_in_a_folder_of_it(client: SyncCommandClient) -> None:
    (client.workspace.path / "sub").mkdir()
    code = "import os; print(os.getcwd())"

    assert Path(client.run(python(code)).stdout.strip()) == client.workspace.path
    result = client.run(python(code), working_directory="sub")
    assert Path(result.stdout.strip()) == client.workspace.path / "sub"
    with pytest.raises(CommandPolicyError, match="outside the workspace"):
        client.run(python(code), working_directory="..")


def test_input_is_given_to_the_program_and_is_empty_by_default(client: SyncCommandClient) -> None:
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"

    assert client.run(python(echo), input="texte é").stdout == "texte é"
    assert client.run(python(echo), input=b"\xff\r\n").stdout_bytes == b"\xff\r\n"
    assert client.run(python(echo)).stdout_bytes == b""
    big = b"x" * 3_000_000
    assert client.run(python(echo), input=big).stdout_bytes == big
    assert client.run(python("pass"), input=big).ok


def test_text_output_keeps_unknown_bytes_and_uses_one_line_end(client: SyncCommandClient) -> None:
    result = client.run(python("import sys; sys.stdout.buffer.write(b'caf\\xe9\\r\\n')"))

    assert result.stdout.encode("utf-8", "surrogateescape") == b"caf\xe9\n"
    assert result.stdout_bytes == b"caf\xe9\r\n"


def test_check_raises_with_the_result(client: SyncCommandClient) -> None:
    with pytest.raises(CommandFailedError, match="exit code 4: broken") as caught:
        client.run(python("import sys; print('broken', file=sys.stderr); exit(4)"), check=True)
    assert caught.value.result.exit_code == 4


def test_a_missing_program_and_a_string_command_are_errors(client: SyncCommandClient) -> None:
    with pytest.raises(CommandNotFoundError, match="no-such-program cannot start"):
        client.run(["no-such-program"])
    with pytest.raises(TypeError, match="not one string"):
        client.run("git status")


def test_too_much_output_stops_the_command(client: SyncCommandClient) -> None:
    with pytest.raises(CommandOutputLimitError, match="more than 1000 bytes"):
        client.run(python("while True: print('x' * 100)"), output_limit=1000)


def _is_running(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return False
    return state != "Z"


_PARENT = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open("child.pid", "w").write(str(child.pid))
{then}
"""


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")
def test_a_timeout_stops_the_child_processes_too(client: SyncCommandClient) -> None:
    with pytest.raises(CommandTimeoutError, match="longer than 1 seconds"):
        client.run(python(_PARENT.format(then="time.sleep(60)")), timeout=1)

    pid = int((client.workspace.path / "child.pid").read_text())
    time.sleep(0.1)
    assert not _is_running(pid)


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")
def test_a_child_that_keeps_the_output_open_does_not_hold_the_result(
    client: SyncCommandClient,
) -> None:
    started = time.monotonic()
    result = client.run(python(_PARENT.format(then="print('done')")))

    assert result.stdout == "done\n"
    assert time.monotonic() - started < 15
    time.sleep(0.1)
    assert not _is_running(int((client.workspace.path / "child.pid").read_text()))


def test_cancellation_stops_the_command(tmp_path: Path) -> None:
    async def scenario() -> float:
        client = CommandClient(tmp_path, policy=ALLOW)
        code = "import time; open('started', 'w'); time.sleep(60); open('ended', 'w')"
        task = asyncio.create_task(client.run(python(code), timeout=60))
        while not (tmp_path / "started").exists():
            await asyncio.sleep(0.01)
        started = time.monotonic()
        task.cancel()
        with pytest.raises((asyncio.CancelledError, ExecutionCancelledError)):
            await task
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 10
    assert not (tmp_path / "ended").exists()


def test_a_command_receives_only_the_allowed_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("PRODUCT_MODE", "service")
    policy = CommandPolicy(inline_scripts="allow", environment=("PRODUCT_MODE",))
    client = SyncCommandClient(tmp_path, policy=policy)

    environment = client.approve(["git"], environment={"lower_case": "1"}).environment
    assert environment["PATH"] == os.environ["PATH"]
    assert environment["PRODUCT_MODE"] == "service"
    assert environment["lower_case"] == "1"
    assert "AWS_SECRET_ACCESS_KEY" not in environment
    printed = client.run(python("import os; print('AWS_SECRET_ACCESS_KEY' in os.environ)"))
    assert printed.stdout == "False\n"
    with pytest.raises(CommandPolicyError, match="not a valid environment variable name"):
        client.approve(["git"], environment={"A=B": "1"})
    with pytest.raises(CommandPolicyError, match="NUL byte"):
        client.approve(["git"], environment={"A": "\x00"})


INLINE = [
    ["bash", "-lc", "echo ok"],
    ["sh", "-e", "-c", "echo ok"],
    ["bash", "script.sh"],
    ["env", "FOO=1", "bash", "-c", "echo ok"],
    ["xargs", "sh", "-c", "echo ok"],
    ["C:\\Program Files\\Git\\bin\\bash.exe", "-c", "echo ok"],
    ["/usr/bin/zsh", "-c", "echo ok"],
    ["cmd.exe", "/c", "dir"],
    ["pwsh", "-Command", "Get-ChildItem"],
    ["python", "-c", "print(1)"],
    ["python3.13", "-I", "-c", "print(1)"],
    ["python3", "-Ic", "print(1)"],
    ["python", "-cprint(1)"],
    ["node", "-e", "1"],
    ["node", "--eval=1"],
    ["perl", "-e", "1"],
    ["ruby", "-e", "1"],
    ["php", "-r", "echo 1;"],
    ["env", "python", "-c", "print(1)"],
    ["python", "-W", "ignore", "-c", "print(1)"],
    ["python", "-X", "dev", "-c", "print(1)"],
    ["node", "--require", "x", "-e", "1"],
    ["node", "app", "-e", "1"],
    ["python3", "--check-hash-based-pycs", "always", "-c", "print(1)"],
    ["node", "--title", "a.b", "-e", "1"],
    ["perl", "-I", "lib/x", "-e", "1"],
    ["node", "build.js", "-e", "production"],
    ["env", "-S", "sh -c 'echo ok'"],
    ["env", "--split-string=python3 -c print(1)"],
    ["rbash", "-c", "echo ok"],
    ["bash5", "-c", "echo ok"],
    ["script", "-qc", "echo ok", "/dev/null"],
    ["node", "--import", "data:text/javascript,console.log(1)", "empty.js"],
    ["node", "--import=data:text/javascript,console.log(1)", "empty.js"],
    ["awk", "BEGIN{print 1}"],
    ["env", "gawk", "BEGIN{print 1}"],
    ["sed", "-n", "1e id", "file.txt"],
    ["python3", "-m", "timeit", "-n1", "print(1)"],
    ["python3", "-mpdb", "-c", "continue", "x.py"],
]


@pytest.mark.parametrize("argv", INLINE)
def test_shells_and_inline_code_are_refused_or_reported(tmp_path: Path, argv: list[str]) -> None:
    with pytest.raises(CommandPolicyError, match="inline_scripts"):
        SyncCommandClient(tmp_path, policy=STRICT).approve(argv)
    with pytest.warns(CommandPolicyWarning, match="cannot check this command"):
        assert SyncCommandClient(tmp_path).approve(argv).argv == tuple(argv)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert SyncCommandClient(tmp_path, policy=ALLOW).approve(argv).argv == tuple(argv)


@pytest.mark.parametrize(
    "argv",
    [
        ["git", "status"],
        ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        ["python3", "script.py", "-c", "config.toml"],
        ["node", "build.js"],
        ["python", "-m", "tool", "-c", "config"],
        ["awk", "-f", "program.awk", "input.txt"],
        ["git", "log", "--grep", "awk"],
        ["python", "-Im", "tool", "-c", "config"],
        ["uv", "run", "pytest"],
    ],
)
def test_programs_and_script_files_pass_the_strict_policy(tmp_path: Path, argv: list[str]) -> None:
    assert SyncCommandClient(tmp_path, policy=STRICT).approve(argv).argv == tuple(argv)


def test_the_warning_names_the_program_and_never_the_code(tmp_path: Path) -> None:
    with pytest.warns(CommandPolicyWarning) as caught:
        SyncCommandClient(tmp_path).approve(["python", "-c", "token = 'hidden'"])
    assert "python runs inline code" in str(caught[0].message)
    assert "hidden" not in str(caught[0].message)


@pytest.mark.parametrize("argv", [[], ["git", ""], ["git", "st\x00atus"]])
def test_empty_and_nul_arguments_are_refused(tmp_path: Path, argv: list[str]) -> None:
    with pytest.raises(CommandPolicyError):
        SyncCommandClient(tmp_path, policy=ALLOW).approve(argv)


@posix_only
def test_a_workspace_given_through_a_symlink_accepts_its_own_folders(tmp_path: Path) -> None:
    (tmp_path / "real" / "sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)

    approved = SyncCommandClient(tmp_path / "link").approve(
        ["git"], working_directory=tmp_path / "link" / "sub"
    )
    assert approved.working_directory == (tmp_path / "real" / "sub").resolve()


def test_shell_text_quotes_each_argument(tmp_path: Path) -> None:
    text = CommandClient(tmp_path).shell_text(["git", "commit", "-m", "a b; c"])
    assert text == "git commit -m 'a b; c'"


def test_another_orbit_uses_the_commands_orbit_of_the_application(tmp_path: Path) -> None:
    app = SimpleNamespace(orbits={"commands": Commands(policy=STRICT, timeout=7)})

    assert Commands.for_application(app, tmp_path).sync.policy is STRICT
    assert Commands.for_application(app, tmp_path).sync.timeout == 7
    default = Commands.for_application(SimpleNamespace(orbits={}), tmp_path).sync
    assert default.policy.inline_scripts == "warn"


def test_invalid_options_are_refused() -> None:
    with pytest.raises(ValueError, match="timeout"):
        Commands(timeout=0)
    with pytest.raises(ValueError, match="inline_scripts"):
        CommandPolicy(inline_scripts="maybe")
    with pytest.raises(TypeError, match="not one string"):
        CommandPolicy(environment="PATH")


_WAIT_FOR_TERM = """
import signal, sys, time
def stop(*_):
    open("cleaned", "w").write("x")
    sys.exit(0)
signal.signal(signal.SIGTERM, {handler})
open("started", "w")
time.sleep(60)
"""


@posix_only
def test_a_stopped_program_can_clean_up(client: SyncCommandClient) -> None:
    with pytest.raises(CommandTimeoutError):
        client.run(python(_WAIT_FOR_TERM.format(handler="stop")), timeout=1)

    assert (client.workspace.path / "cleaned").exists()


@posix_only
def test_a_program_that_ignores_the_request_to_end_is_killed(client: SyncCommandClient) -> None:
    started = time.monotonic()
    with pytest.raises(CommandTimeoutError):
        client.run(python(_WAIT_FOR_TERM.format(handler="signal.SIG_IGN")), timeout=1)

    assert time.monotonic() - started < 5


def test_a_stop_keeps_the_output_that_was_read(client: SyncCommandClient) -> None:
    code = "import time; print('first', flush=True); time.sleep(60)"
    with pytest.raises(CommandTimeoutError) as late:
        client.run(python(code), timeout=1)
    assert late.value.result.stdout == "first\n"

    with pytest.raises(CommandOutputLimitError) as large:
        client.run(python("while True: print('x' * 100)"), output_limit=1000)
    assert len(large.value.result.stdout_bytes) == 1000
    assert large.value.result.truncated


def test_truncate_keeps_the_start_and_the_total_size(client: SyncCommandClient) -> None:
    result = client.run(
        python("import sys; sys.stdout.write('a' + 'x' * 299999)"),
        output_limit=1000,
        truncate=True,
    )

    assert result.ok and result.truncated
    assert result.stdout_bytes == b"a" + b"x" * 999
    assert (result.stdout_size, result.stderr_size) == (300000, 0)
    assert not client.run(python("print('x')")).truncated


def test_each_output_has_its_own_limit(client: SyncCommandClient) -> None:
    code = "import sys; sys.stdout.write('o' * 5000); sys.stdout.flush(); sys.stderr.write('why')"
    result = client.run(python(code), output_limit=1000, truncate=True)

    assert (len(result.stdout_bytes), result.stderr) == (1000, "why")


def test_approve_keeps_the_two_groups_of_variables(tmp_path: Path) -> None:
    client = SyncCommandClient(tmp_path, policy=ALLOW)

    approved = client.approve(["git"], environment={"PATH": "own"})

    assert approved.inherited_environment["PATH"] == os.environ["PATH"]
    assert approved.own_environment == {"PATH": "own"}
    assert approved.environment["PATH"] == "own"
    assert approved.working_directory == client.workspace.path


def test_with_limits_changes_only_the_given_limit(tmp_path: Path) -> None:
    client = SyncCommandClient(tmp_path, policy=STRICT, timeout=5, output_limit=10)

    other = client.with_limits(timeout=60)

    assert (other.timeout, other.output_limit, other.policy) == (60, 10, STRICT)
    assert other.workspace.path == client.workspace.path
    assert client.timeout == 5
    assert client.with_limits(output_limit=20).timeout == 5
    limited = CommandClient(tmp_path).with_limits(timeout=60)
    assert isinstance(limited, CommandClient) and limited.sync.timeout == 60


@pytest.mark.parametrize("limits", [{"timeout": 0}, {"output_limit": -1}])
def test_a_limit_of_zero_or_less_is_refused(tmp_path: Path, limits: dict[str, int]) -> None:
    name = next(iter(limits))
    for make in (
        lambda: SyncCommandClient(tmp_path, **limits),
        lambda: SyncCommandClient(tmp_path).with_limits(**limits),
        lambda: Commands(**limits),
    ):
        with pytest.raises(ValueError, match=f"{name} must be greater than zero"):
            make()
