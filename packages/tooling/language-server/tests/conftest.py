import pytest
from stackemic.tooling import trust as trust_store


@pytest.fixture(autouse=True)
def _trusted_tmp_path(tmp_path, monkeypatch):
    """Keep the trust file of each test under tmp_path and trust tmp_path itself."""
    store = tmp_path / "trust-config" / trust_store.TRUST_FILE_NAME
    monkeypatch.setattr(trust_store, "trust_file", lambda: store)
    trust_store.trust(tmp_path)
