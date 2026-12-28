from pathlib import Path

import pytest
from stackemic.paths.file_url import path_from_file_url


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("file://server/share/a%20b.py", "//server/share/a b.py"),
        ("file://server/share/a%2520b.py", "//server/share/a%20b.py"),
        ("file://server/share/a%252Fb.py", "//server/share/a%2Fb.py"),
        ("file://localhost/tmp/a%20b.py", "/tmp/a b.py"),
        ("file:///tmp/a%2520b.py", "/tmp/a%20b.py"),
        ("file://server/share/caf%C3%A9.py", "//server/share/café.py"),
    ],
)
def test_file_url_decodes_local_and_unc_paths_once(uri, expected):
    assert path_from_file_url(uri) == Path(expected)


def test_file_url_rejects_non_file_scheme():
    with pytest.raises(ValueError, match="file URL"):
        path_from_file_url("https://server/share/example.py")
