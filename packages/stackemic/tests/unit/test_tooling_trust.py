import json
import logging

import pytest
from stackemic.tooling import trust as trust_store
from stackemic.tooling.cli import main


@pytest.fixture
def trust_path(tmp_path, monkeypatch):
    """Keep the trust file of each test under tmp_path."""
    store = tmp_path / "config" / trust_store.TRUST_FILE_NAME
    monkeypatch.setattr(trust_store, "trust_file", lambda: store)
    return store


def test_trust_round_trip(tmp_path, trust_path):
    project = tmp_path / "project"
    project.mkdir()

    assert trust_store.trusted_paths() == ()
    assert trust_store.is_trusted(project) is False

    trust_store.trust(project)

    assert trust_store.trusted_paths() == (project.resolve(),)
    assert trust_store.is_trusted(project) is True
    assert json.loads(trust_path.read_text(encoding="utf-8")) == [str(project.resolve())]

    trust_store.untrust(project)

    assert trust_store.trusted_paths() == ()
    assert trust_store.is_trusted(project) is False


def test_trust_file_is_private(tmp_path, trust_path):
    project = tmp_path / "project"
    project.mkdir()

    trust_store.trust(project)

    assert trust_path.stat().st_mode & 0o777 == 0o600
    assert not list(trust_path.parent.glob(".trusted-*.tmp"))


def test_a_path_inside_a_trusted_root_is_trusted(tmp_path, trust_path):
    project = tmp_path / "project"
    nested = project / "apps" / "shop"
    nested.mkdir(parents=True)
    sibling = tmp_path / "project-other"
    sibling.mkdir()

    trust_store.trust(project)

    assert trust_store.is_trusted(nested) is True
    assert trust_store.is_trusted(project) is True
    assert trust_store.is_trusted(sibling) is False


def test_a_symlink_resolves_to_its_target(tmp_path, trust_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "src").mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    trust_store.trust(link)

    assert trust_store.trusted_paths() == (real.resolve(),)
    assert trust_store.is_trusted(real / "src") is True
    assert trust_store.is_trusted(link / "src") is True


def test_a_symlink_inside_a_trusted_root_does_not_extend_trust(tmp_path, trust_path):
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (trusted / "escape").symlink_to(outside, target_is_directory=True)

    trust_store.trust(trusted)

    assert trust_store.is_trusted(trusted / "escape") is False


def test_a_malformed_trust_file_counts_as_empty_and_logs_one_warning(tmp_path, trust_path, caplog):
    project = tmp_path / "project"
    project.mkdir()
    trust_path.parent.mkdir(parents=True, exist_ok=True)
    trust_path.write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="stackemic.tooling.trust"):
        assert trust_store.trusted_paths() == ()
        assert trust_store.is_trusted(project) is False

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert all("trusted-workspaces.json" in r.getMessage() for r in warnings)

    trust_store.trust(project)

    assert trust_store.is_trusted(project) is True


def test_a_trust_file_with_non_string_entries_counts_as_empty(tmp_path, trust_path):
    trust_path.parent.mkdir(parents=True, exist_ok=True)
    trust_path.write_text(json.dumps({"paths": [1, 2]}), encoding="utf-8")

    assert trust_store.trusted_paths() == ()


def test_cli_trust_add_list_and_remove(tmp_path, trust_path, capsys):
    project = tmp_path / "project"
    project.mkdir()

    assert main(["trust", "add", str(project)]) == 0
    capsys.readouterr()

    assert main(["trust", "list"]) == 0
    assert str(project.resolve()) in capsys.readouterr().out

    assert main(["trust", "remove", str(project)]) == 0
    capsys.readouterr()

    assert main(["trust", "list"]) == 0
    assert capsys.readouterr().out == ""
    assert trust_store.is_trusted(project) is False
