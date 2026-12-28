from __future__ import annotations

import builtins

import pytest
from stackemic.plugins.middleware import Middleware


def _deny_compression_import(monkeypatch):
    original = builtins.__import__

    def import_without_gzip(name, *args, **kwargs):
        if name == "starlette.middleware.gzip":
            raise ModuleNotFoundError("No module named 'starlette'", name="starlette")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_gzip)


def test_requested_compression_reports_missing_dependency(monkeypatch):
    _deny_compression_import(monkeypatch)

    with pytest.raises(
        (ImportError, RuntimeError, ValueError), match="compression|Starlette|starlette"
    ):
        Middleware(compression=True).build(None)


def test_disabled_compression_does_not_require_starlette(monkeypatch):
    _deny_compression_import(monkeypatch)

    assert Middleware(compression=False).build(None).middlewares == ()
