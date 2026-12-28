"""The policy that every command passes before it starts."""

from __future__ import annotations

import os
import re
import sys
import warnings
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from stackemic.orbits import WorkspaceRoot

from .errors import CommandPolicyError, CommandPolicyWarning
from .types import ApprovedCommand, CommandSpec

InlineScripts = Literal["warn", "refuse", "allow"]

_POSIX_ENVIRONMENT = (
    "PATH",
    "HOME",
    "USER",
    "SHELL",
    "TERM",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
)
# Windows programs do not start, or do not find their folders, without these.
_WINDOWS_ENVIRONMENT = (
    "APPDATA",
    "COMSPEC",
    "LOCALAPPDATA",
    "PATHEXT",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "WINDIR",
)
DEFAULT_ENVIRONMENT: tuple[str, ...] = (
    (*_POSIX_ENVIRONMENT, *_WINDOWS_ENVIRONMENT) if sys.platform == "win32" else _POSIX_ENVIRONMENT
)
"""The variables of the application process that a command receives by default."""

# Programs that run shell scripts. An argument that names one of them is found at
# any position. The pattern also covers restricted and versioned names such as rbash or bash5.
_SHELL = re.compile(
    r"r?(?:ba|z|k|mk|pdk|c|tc|da|a|y|o|ys|fi)?sh[0-9.]*"
    r"|busybox|toybox|cmd|powershell|pwsh|elvish|nu|xonsh|tclsh[0-9.]*|wish[0-9.]*"
)

# Wrappers that run a command line given as one argument, so the policy cannot see it.
_WRAPPERS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    # env -S "sh -c ..." splits one argument into a new command line.
    (re.compile(r"env"), re.compile(r"-[^-]*S.*|--split-string(?:=.*)?")),
    # script -c CMD runs CMD through $SHELL.
    (re.compile(r"script"), re.compile(r"-[^-]*c.*|--command(?:=.*)?")),
    # xargs, find, and parallel can start a shell only through a shell name, which the
    # shell check already finds.
)

# Programs whose first operand is a program text unless a program file is given.
_PROGRAM_TEXT = re.compile(r"(?:g|m|n|busybox-)?awk|sed|jq")
_PROGRAM_FILE = re.compile(r"-[^-]*f.*|--file(?:=.*)?|--from-file(?:=.*)?")

# Programs that start the command given in their remaining arguments.
_LAUNCHERS = re.compile(
    r"env|xargs|nice|nohup|timeout|sudo|doas|time|stdbuf|ionice|chrt|taskset|exec|strace"
)


@dataclass(frozen=True)
class _Interpreter:
    """How one interpreter family reads its options.

    ``inline`` matches an option that runs code from the command line. With
    ``script_ends_options`` (Python), the first argument that is not an option is the
    script, and the arguments after it belong to the script; ``values`` are the options
    whose next argument is their value, and ``module`` matches the ``-m`` option. For the
    other interpreters, an inline-code option anywhere after the interpreter counts,
    also after the script.
    """

    program: re.Pattern[str]
    inline: re.Pattern[str]
    script_ends_options: bool = False
    values: frozenset[str] = frozenset()
    module: re.Pattern[str] | None = None


_PYTHON_FLAGS = "bBdEhiIOPqsSuvVx"

# Python modules that run code given on the command line.
_PYTHON_INLINE_MODULES = frozenset({"timeit", "pdb", "code", "runpy", "doctest", "trace"})

# Interpreters and the arguments that make them run code given on the command line.
_INTERPRETERS: tuple[_Interpreter, ...] = (
    # python -c CODE, also inside a flag cluster such as -Ic or -cCODE.
    _Interpreter(
        program=re.compile(r"(?:python[0-9.]*w?|py|pypy[0-9.]*)"),
        inline=re.compile(rf"-[{_PYTHON_FLAGS}]*c.*"),
        script_ends_options=True,
        values=frozenset({"-W", "-X", "--check-hash-based-pycs"}),
        module=re.compile(rf"-[{_PYTHON_FLAGS}]*m(.*)"),
    ),
    _Interpreter(
        program=re.compile(r"(?:node|nodejs)"),
        inline=re.compile(
            r"-(?:e|p|pe|ep)|--(?:eval|print)(?:=.*)?|(?:--(?:import|require|loader)=)?data:.*"
        ),
    ),
    _Interpreter(program=re.compile(r"(?:deno|bun)"), inline=re.compile(r"eval|-e|--eval(?:=.*)?")),
    _Interpreter(program=re.compile(r"perl[0-9.]*"), inline=re.compile(r"-[^-]*[eE].*")),
    _Interpreter(program=re.compile(r"ruby[0-9.]*"), inline=re.compile(r"-[^-]*e.*")),
    _Interpreter(program=re.compile(r"php[0-9.]*"), inline=re.compile(r"-[rBRE].*")),
    _Interpreter(
        program=re.compile(r"(?:lua[0-9.]*|luajit|osascript)"), inline=re.compile(r"-e.*")
    ),
)


def _runs_inline_code(interpreter: _Interpreter, arguments: Sequence[str]) -> bool:
    if not interpreter.script_ends_options:
        return any(interpreter.inline.fullmatch(argument) for argument in arguments)
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if interpreter.inline.fullmatch(argument):
            return True
        module = interpreter.module.fullmatch(argument) if interpreter.module else None
        if module is not None:
            name = module.group(1) or (arguments[index + 1] if index + 1 < len(arguments) else "")
            return name.split(".")[0] in _PYTHON_INLINE_MODULES
        if argument in interpreter.values:
            index += 2
            continue
        if argument == "--" or not argument.startswith("-"):
            return False
        index += 1
    return False


def _program_name(argument: str) -> str:
    """The lower-case program name of an argument: no folder, no Windows suffix."""

    name = re.split(r"[\\/]", argument)[-1].lower()
    for suffix in (".exe", ".com", ".bat", ".cmd"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def find_inline_scripts(argv: Sequence[str]) -> Iterator[str]:
    """Describe each argument that starts a shell or runs code from the command line."""
    for index, argument in enumerate(argv):
        name = _program_name(argument)
        later = argv[index + 1 :]
        if _SHELL.fullmatch(name):
            yield f"it runs the shell {name}"
        for wrapper, option in _WRAPPERS:
            if wrapper.fullmatch(name) and any(option.fullmatch(value) for value in later):
                yield f"{name} runs a command line given as one argument"
        starts_program = index == 0 or any(
            _LAUNCHERS.fullmatch(_program_name(value)) for value in argv[:index]
        )
        if (
            starts_program
            and _PROGRAM_TEXT.fullmatch(name)
            and not any(_PROGRAM_FILE.fullmatch(value) for value in later)
        ):
            yield f"{name} runs a program text; give it a program file"
        for interpreter in _INTERPRETERS:
            if interpreter.program.fullmatch(name) and _runs_inline_code(interpreter, later):
                yield f"{name} runs inline code"


_ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class CommandPolicy:
    """What a command may do. The policy checks the command line; it is not a sandbox.

    It always refuses an empty argument, a NUL byte, and a working directory outside the
    workspace. A program that the policy does not know can still run code.
    """

    inline_scripts: InlineScripts = "warn"
    """What happens to a shell (``bash``, ``cmd``) or inline code (``python -c``, ``node -e``).

    ``"warn"`` runs it with a ``CommandPolicyWarning``, ``"refuse"`` raises
    ``CommandPolicyError``, and ``"allow"`` runs it.
    """
    environment: tuple[str, ...] = ()
    """More variables of the application process that each command receives.

    A command receives ``DEFAULT_ENVIRONMENT``, these names, and the variables given with the
    command. Every other variable, such as a secret of the application, stays out.
    """

    def __post_init__(self) -> None:
        if self.inline_scripts not in ("warn", "refuse", "allow"):
            raise ValueError("CommandPolicy inline_scripts must be 'warn', 'refuse', or 'allow'.")
        if isinstance(self.environment, str):
            raise TypeError("CommandPolicy environment must hold variable names, not one string.")
        object.__setattr__(self, "environment", tuple(self.environment))

    def approve(
        self,
        spec: CommandSpec,
        workspace: WorkspaceRoot,
        *,
        check_arguments: bool = True,
    ) -> ApprovedCommand:
        """Return the command as it runs, or raise ``CommandPolicyError``."""
        _check_argv(spec.argv)
        if check_arguments and self.inline_scripts != "allow":
            self._check_scripts(spec.argv)
        directory = workspace.resolve(spec.working_directory or ".")
        if not workspace.contains(directory):
            raise CommandPolicyError("The working directory is outside the workspace")
        return ApprovedCommand(
            argv=spec.argv,
            working_directory=directory,
            inherited_environment=_inherited((*DEFAULT_ENVIRONMENT, *self.environment)),
            own_environment=_checked_environment(spec.environment),
        )

    def _check_scripts(self, argv: Sequence[str]) -> None:
        reason = next(find_inline_scripts(argv), None)
        if reason is None:
            return
        if self.inline_scripts == "refuse":
            raise CommandPolicyError(
                f"The command is refused: {reason}. "
                'CommandPolicy(inline_scripts="allow") accepts it'
            )
        warnings.warn(
            f"The policy cannot check this command: {reason}. "
            'Pass CommandPolicy(inline_scripts="refuse") to refuse it, or "allow" to accept it.',
            CommandPolicyWarning,
            stacklevel=4,
        )


def _check_argv(argv: Sequence[str]) -> None:
    if not argv:
        raise CommandPolicyError("The command is empty")
    for value in argv:
        if not isinstance(value, str) or not value:
            raise CommandPolicyError("Each command argument must be a non-empty string")
        if "\x00" in value:
            raise CommandPolicyError("A command argument contains a NUL byte")


def _inherited(names: Iterable[str]) -> dict[str, str]:
    return {name: os.environ[name] for name in names if name in os.environ}


def _checked_environment(environment: Mapping[str, str]) -> dict[str, str]:
    checked: dict[str, str] = {}
    for name, value in environment.items():
        if not _ENVIRONMENT_NAME.fullmatch(name):
            raise CommandPolicyError(f"{name!r} is not a valid environment variable name")
        if "\x00" in str(value):
            raise CommandPolicyError(f"The environment variable {name} contains a NUL byte")
        checked[name] = str(value)
    return checked


__all__ = ["DEFAULT_ENVIRONMENT", "CommandPolicy", "find_inline_scripts"]
