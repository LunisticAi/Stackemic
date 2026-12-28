"""A merged application runs on the root's settings: what it sets for itself is never silent."""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any

import pytest
from stackemic import BaseModel, JobsConfig, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.runtime.boot.app.applications import root_owned_settings

pytest.importorskip("cryptography")

from stackemic.mesh import LocalNetwork, LocalTransport, Network


class MergedThing(BaseModel):
    __tablename__ = "merged_setting_things"

    title: str = ""


class RootThing(BaseModel):
    __tablename__ = "merged_setting_roots"

    title: str = ""


def _app(tmp_path: Path, name: str, stacks: list[Any], **options: Any) -> Stackemic:
    return Stackemic(
        name,
        stacks=stacks,
        database=SQLite(str(tmp_path / f"{name}.db")),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        project_root=tmp_path / name,
        policy_defaults={"auth": {"enabled": False}},
        **options,
        access=Access(permissions=("client", "runner")),
    )


def _network() -> Network:
    return Network(transport=LocalTransport(LocalNetwork()), roles=("client",))


def _compose(
    tmp_path: Path, child_options: dict[str, Any], mode: str = "merge", **root_options: Any
):
    child = _app(tmp_path, "child", [Stack(MergedThing)], **child_options)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        root = _app(
            tmp_path,
            "root",
            [Stack(RootThing)],
            apps=[child],
            apps_modes={"child": mode},
            **root_options,
        )
    merged = [w for w in caught if "Merged application 'child'" in str(w.message)]
    return root, merged


def test_root_owned_settings_of_a_merged_application_are_named_in_one_warning(tmp_path):
    _, merged = _compose(
        tmp_path,
        {
            "prefix": "/kid",
            "max_body_bytes": 64,
            "cors": {"allow_origins": ["https://example.com"]},
            "debug_errors": True,
            "seeds": {MergedThing: [{"title": "seed"}]},
            "seed_on_startup": True,
            "seed_profile": "demo",
        },
    )
    assert len(merged) == 1
    assert merged[0].category is UserWarning
    message = str(merged[0].message)
    for name in (
        "cors",
        "debug_errors",
        "max_body_bytes",
        "prefix",
        "seed_on_startup",
        "seed_profile",
        "seeds",
    ):
        assert name in message
    assert "preserve mode" in message
    # The warning points at the Stackemic(...) call of the root, not at framework code.
    assert Path(merged[0].filename) == Path(__file__)


def test_a_merged_application_with_default_settings_gives_no_warning(tmp_path):
    _, merged = _compose(tmp_path, {"cors": None, "seeds": {}})
    assert merged == []


def test_a_preserved_application_keeps_its_settings_without_a_warning(tmp_path):
    _, merged = _compose(tmp_path, {"prefix": "/kid", "max_body_bytes": 64}, mode="preserve")
    assert merged == []


def test_a_merged_application_with_jobs_needs_a_root_with_jobs(tmp_path):
    with pytest.raises(ValueError, match="Merged application 'child' configures jobs="):
        _compose(tmp_path, {"jobs": JobsConfig()})


def test_the_jobs_config_of_a_merged_application_is_replaced_by_the_root_one(tmp_path):
    root, merged = _compose(
        tmp_path,
        {"jobs": JobsConfig(max_concurrent_jobs=3)},
        jobs=JobsConfig(max_concurrent_jobs=1),
    )
    assert root.jobs.config.max_concurrent_jobs == 1
    assert len(merged) == 1 and "jobs" in str(merged[0].message)


def test_a_merged_application_with_a_network_needs_a_root_with_a_network(tmp_path):
    with pytest.raises(ValueError, match="Merged application 'child' configures network="):
        _compose(tmp_path, {"network": _network()})


def test_the_network_of_a_merged_application_is_replaced_by_the_root_one(tmp_path):
    root, merged = _compose(tmp_path, {"network": _network()}, network=_network())
    assert root.network is not None
    assert len(merged) == 1 and "network" in str(merged[0].message)


def test_the_files_of_a_merged_application_are_named_in_the_warning(tmp_path):
    from stackemic import Files

    _, merged = _compose(tmp_path, {"files": Files(root=tmp_path / "kid-files")})
    assert len(merged) == 1
    assert "files" in str(merged[0].message)


def test_only_known_root_owned_settings_are_recorded():
    assert root_owned_settings(prefix="", cors=None, seeds={}) == ()
    assert root_owned_settings(prefix="/x", max_body_bytes=10) == ("max_body_bytes", "prefix")
    with pytest.raises(TypeError, match="not a root-owned setting: stacks"):
        root_owned_settings(stacks=[])
