from __future__ import annotations

import pytest
from stackemic.files.errors import FilePathError
from stackemic.files.paths import relative_parts, tenant_parts


@pytest.mark.parametrize(
    ("path", "parts"),
    [
        ("a.txt", ("a.txt",)),
        ("reports/2026/a.json", ("reports", "2026", "a.json")),
        ("é/ü.txt", ("é", "ü.txt")),
        ("/".join(["x" * 255] * 4), ("x" * 255,) * 4),
        ("a" * 255, ("a" * 255,)),
        ("COMX/file", ("COMX", "file")),
        ("_stackemicx/a", ("_stackemicx", "a")),
        ("sub/_stackemic", ("sub", "_stackemic")),
        (".hidden", (".hidden",)),
        ("a b/c", ("a b", "c")),
    ],
)
def test_accepts(path, parts):
    assert relative_parts(path) == parts


@pytest.mark.parametrize(
    "path",
    [
        "",  # empty
        "x" * 1025,  # too long
        "/abs",  # leading slash
        "a\\b",  # backslash
        "C:/x",  # colon
        "a\x00b",  # NUL
        "a\x1fb",  # control character
        "a\nb",
        "a<b",
        "a>b",
        'a"b',
        "a|b",
        "a?b",
        "a*b",
        "a//b",  # empty segment
        "a/",  # trailing slash gives an empty segment
        "a/./b",  # dot segment
        "a/../b",  # dot-dot segment
        "..",
        "a" * 256,  # segment above 255 bytes
        "é" * 128,  # 256 bytes
        "a.",  # ends with dot
        "a /b",  # ends with space
        "name ",
        "CON",
        "con.txt",
        "Aux.tar.gz",
        "dir/NUL",
        "lpt9.log",
        "COM1",
        "_stackemic/x",
        "_tenants/x",
        "_tenants",
        b"bytes",  # not a str
    ],
)
def test_refuses(path):
    with pytest.raises(FilePathError):
        relative_parts(path)


def test_allow_empty_only_for_blank():
    assert relative_parts("", allow_empty=True) == ()
    assert relative_parts("a/b", allow_empty=True) == ("a", "b")
    with pytest.raises(FilePathError):
        relative_parts("/", allow_empty=True)
    with pytest.raises(FilePathError):
        relative_parts("_tenants", allow_empty=True)


def test_tenant_parts():
    assert tenant_parts(None) == ()
    assert tenant_parts("acme") == ("_tenants", "acme")


@pytest.mark.parametrize("tenant", ["..", "../x", "a/b", "C:x"])
def test_tenant_parts_refuses_traversal(tenant):
    with pytest.raises(FilePathError):
        tenant_parts(tenant)
