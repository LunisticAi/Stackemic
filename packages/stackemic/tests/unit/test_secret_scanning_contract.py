import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def test_secret_scanning_is_history_complete_and_supply_chain_pinned() -> None:
    workflow = (ROOT / ".github/workflows/secret-scanning.yml").read_text(encoding="utf-8")

    assert "fetch-depth: 0" in workflow
    assert 'GITLEAKS_VERSION: "8.30.1"' in workflow
    assert re.search(r'GITLEAKS_SHA256: "[0-9a-f]{64}"', workflow)
    assert "sha256sum --check" in workflow
    assert "gitleaks git --redact --verbose" in workflow
    assert "gitleaks/gitleaks-action@" not in workflow


def test_secret_allowlist_uses_exact_historical_fingerprints() -> None:
    entries = [
        line
        for line in (ROOT / ".gitleaksignore").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]

    assert len(entries) == 50
    assert all(re.fullmatch(r"[0-9a-f]{40}:.+:[a-z0-9-]+:[0-9]+", entry) for entry in entries)
    assert len(entries) == len(set(entries))


def test_secret_configuration_allows_only_exact_example_values() -> None:
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))
    (values,) = config["allowlists"]

    assert config["extend"] == {"useDefault": True}
    assert values["regexTarget"] == "secret"
    assert all(value.startswith("^") and value.endswith("$") for value in values["regexes"])
    assert "paths" not in values
