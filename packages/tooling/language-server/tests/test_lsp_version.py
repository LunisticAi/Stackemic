from __future__ import annotations

import builtins

import pytest
from stackemic.version import __version__
from stackemic_lsp import server


def test_version_prints_canonical_version_without_loading_pygls(capsys, monkeypatch) -> None:
    original_import = builtins.__import__

    def reject_pygls(name, *args, **kwargs):
        if name == "pygls" or name.startswith("pygls."):
            raise AssertionError("--version must not import pygls")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_pygls)

    assert server.main(["--version"]) == 0
    assert capsys.readouterr().out == f"stackemic-lsp {__version__}\n"


def test_help_prints_the_options_and_does_not_start_the_server(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as stopped:
        server.main(["--help"])

    assert stopped.value.code == 0
    assert "--project-root" in capsys.readouterr().out
