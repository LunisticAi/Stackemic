import pytest
from stackemic.tooling import trust as trust_store


@pytest.fixture(autouse=True)
def _trusted_tmp_path(tmp_path, tmp_path_factory, monkeypatch):
    """Keep the trust file of each test outside tmp_path and trust tmp_path itself.

    The trust file lives in a folder next to the test folder, so that a test which writes
    a client surface or a release bundle into tmp_path does not find it there. Analysis that
    imports project code only runs for trusted workspaces. A test that checks the untrusted
    path calls ``trust.untrust(tmp_path)``.
    """
    store = tmp_path_factory.mktemp("trust-config") / trust_store.TRUST_FILE_NAME
    monkeypatch.setattr(trust_store, "trust_file", lambda: store)
    trust_store.trust(tmp_path)
