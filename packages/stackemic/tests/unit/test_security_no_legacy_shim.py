from pathlib import Path


def test_no_global_legacy_auth_shim_present() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    files = [
        repo_root / "tests" / "conftest.py",
        repo_root / "stackemic" / "tests" / "conftest.py",
    ]
    banned_markers = [
        "_legacy_public_test_policy_defaults",
        'monkeypatch.setattr(RuntimeStackemic, "__init__"',
    ]

    for path in [path for path in files if path.exists()]:
        content = path.read_text(encoding="utf-8")
        for marker in banned_markers:
            assert marker not in content, f"legacy auth shim marker found in {path}: {marker}"
