from __future__ import annotations

import tomllib
from pathlib import Path


def test_optional_dependency_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    with (root / "packages/stackemic/pyproject.toml").open("rb") as handle:
        data = tomllib.load(handle)  # type: ignore[arg-type]

    extras = data["project"]["optional-dependencies"]
    assert "metrics" not in extras
    assert "prometheus-client" not in " ".join(
        str(item) for values in extras.values() for item in values
    )
    assert "slowapi" not in " ".join(str(item) for values in extras.values() for item in values)

    docs = [
        (root / "docs/user/01-start/01-install.md").read_text(encoding="utf-8"),
        (root / "docs/user/06-capabilities/07-rate-limiting.md").read_text(encoding="utf-8"),
        (root / "docs/user/09-operate/03-production.md").read_text(encoding="utf-8"),
        (root / "docs/user/09-operate/02-security.md").read_text(encoding="utf-8"),
    ]
    joined = "\n".join(docs)
    assert "prometheus-client" not in joined
    assert "slowapi" not in joined
