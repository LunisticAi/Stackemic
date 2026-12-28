"""A merged application contributes its network declarations to the root as data."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("cryptography")

from stackemic import (
    GET,
    BaseModel,
    JobsConfig,
    Network,
    NetworkContribution,
    Service,
    Stack,
    Stackemic,
)
from stackemic.access import Access
from stackemic.core.stacks.identity import PublicNames
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, LocalTransport, NetworkConfigError
from stackemic.mesh.admission import JobPolicy
from stackemic.runtime.boot.app.applications import (
    ApplicationContribution,
    bind_application_registry,
)
from stackemic.runtime.network.rpc import build_exposed

from ..integration._network_policy_apps import AlphaProbe, BetaProbe


class ContributedRecord(BaseModel):
    __tablename__ = "contributed_records"
    title: str


class ContributedStack(Stack(ContributedRecord)):
    @GET("status", permissions=["client"])
    def status(self) -> dict[str, bool]:
        return {"ok": True}


class RootRecord(BaseModel):
    __tablename__ = "contribution_root_records"
    title: str


GATEWAY = Service(target="127.0.0.1:9000", permissions=("client",))


def _contribution(**overrides: Any) -> NetworkContribution:
    values: dict[str, Any] = {
        "queues": ("child",),
        "scopes": {ContributedRecord: "owner"},
        "expose": (ContributedStack.status,),
        "lease_permissions": {"child.": ("runner",)},
        "advertised_keys": ("child_key",),
        "services": {"gateway": GATEWAY},
        "labels": ("gpu",),
    }
    return NetworkContribution(**{**values, **overrides})


def _child(tmp_path: Path, contribution: NetworkContribution | None) -> Stackemic:
    return Stackemic(
        "contributing-child",
        stacks=[ContributedStack],
        database=SQLite(str(tmp_path / "child.db")),
        network_contribution=contribution,
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )


def _network(**overrides: Any) -> Network:
    values: dict[str, Any] = {
        "transport": LocalTransport(LocalNetwork()),
        "roles": ("runner", "client"),
        "job_permissions": ("client",),
        "claim_permissions": ("runner",),
    }
    return Network(**{**values, **overrides})


def _root(tmp_path: Path, child: Stackemic, network: Network | None, **options: Any) -> Stackemic:
    return Stackemic(
        "contribution-root",
        stacks=[Stack(RootRecord)],
        apps=[child],
        apps_modes={child.name: "merge"},
        database=SQLite(str(tmp_path / "root.db")),
        network=network,
        jobs=JobsConfig(),
        project_root=tmp_path,
        **options,
        access=Access(permissions=("client", "runner")),
    )


def test_root_network_holds_the_declarations_of_a_merged_child(tmp_path: Path) -> None:
    contribution = _contribution()
    root = _root(
        tmp_path,
        _child(tmp_path, contribution),
        _network(
            queues=("root",),
            job_permissions=("client",),
            labels=("linux",),
            services={"root-service": Service(target="127.0.0.1:9001", permissions=("admin",))},
        ),
    )

    config = root.network.config
    assert config.queues == ("root", "child")
    assert set(config.labels) == {"linux", "gpu"}
    assert set(config.services) == {"root-service", "gateway"}
    assert config.services["gateway"] == GATEWAY
    assert config.scopes[ContributedRecord] == "owner"
    assert len(config.expose) == 1
    assert config.lease_permissions["child."] == ("runner",)
    assert config.advertised_keys == ("child_key",)


def test_a_root_and_a_contribution_keep_their_own_advertised_keys(tmp_path: Path) -> None:
    root = _root(
        tmp_path, _child(tmp_path, _contribution()), _network(advertised_keys=("root_key",))
    )

    assert root.network.config.advertised_keys == ("root_key", "child_key")


def test_contributed_endpoint_resolves_to_the_merged_route(tmp_path: Path) -> None:
    root = _root(tmp_path, _child(tmp_path, _contribution()), _network())

    exposed = build_exposed(root, root.network.config.expose)

    route = next(iter(exposed.values())).route
    assert route.application_id == "contributing-child"
    assert route.method_name == "status"


def test_contributing_child_builds_no_network_of_its_own(tmp_path: Path) -> None:
    child = _child(tmp_path, _contribution())

    assert child.network is None
    assert not list(tmp_path.glob("*.network"))


def test_advertised_functions_of_a_child_reach_the_root_network(tmp_path: Path) -> None:
    def models() -> list[str]:
        return []

    child = _child(tmp_path, _contribution(advertise={"models": models}))

    config = _root(tmp_path, child, _network()).network.config

    assert dict(config.advertise) == {"models": models}
    assert "models" in config.advertised_keys


def test_two_declarations_of_one_advertised_function_name_conflict(tmp_path: Path) -> None:
    child = _child(tmp_path, _contribution(advertise={"models": lambda: 1}))

    with pytest.raises(NetworkConfigError, match="contributing-child.*advertised_keys"):
        _root(tmp_path, child, _network(advertise={"models": lambda: 2}))


def test_contribution_raises_no_ignored_setting_warning(
    tmp_path: Path, recwarn: pytest.WarningsRecorder
) -> None:
    _root(tmp_path, _child(tmp_path, _contribution()), _network())

    assert not [item for item in recwarn if "no effect" in str(item.message)]


def test_root_without_a_network_refuses_a_contribution(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="network="):
        _root(tmp_path, _child(tmp_path, _contribution()), None)


def test_application_applies_its_own_contribution_to_its_own_network(tmp_path: Path) -> None:
    api = Stackemic(
        "standalone-contribution",
        stacks=[ContributedStack],
        database=SQLite(str(tmp_path / "own.db")),
        network=_network(),
        network_contribution=_contribution(queues=()),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )

    assert api.network.config.services["gateway"] == GATEWAY


def test_preserved_child_keeps_its_declarations(tmp_path: Path) -> None:
    root = Stackemic(
        "preserving-root",
        stacks=[Stack(RootRecord)],
        apps=[_child(tmp_path, _contribution())],
        apps_modes={"contributing-child": "preserve"},
        database=SQLite(str(tmp_path / "root.db")),
        network=_network(),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )

    assert "gateway" not in root.network.config.services


@pytest.mark.parametrize(
    "network_options,contribution_options,field",
    [
        (
            {"services": {"gateway": Service(target="127.0.0.1:1", permissions=("client",))}},
            {},
            "services",
        ),
        ({"scopes": {ContributedRecord: "multi_writer"}}, {}, "scopes"),
        ({"lease_permissions": {"child.": ("client",)}}, {}, "lease_permissions"),
        ({"advertised_keys": ("child_key",)}, {}, "advertised_keys"),
    ],
    ids=["services", "scopes", "lease_permissions", "advertised_keys"],
)
def test_conflicting_declaration_names_the_child(
    tmp_path: Path,
    network_options: dict[str, Any],
    contribution_options: dict[str, Any],
    field: str,
) -> None:
    child = _child(tmp_path, _contribution(**contribution_options))

    with pytest.raises(NetworkConfigError, match=rf"contributing-child.*{field}"):
        _root(tmp_path, child, _network(**network_options))


def test_equal_declarations_do_not_conflict(tmp_path: Path) -> None:
    root = _root(
        tmp_path,
        _child(tmp_path, _contribution()),
        _network(services={"gateway": GATEWAY}, queues=("child",), job_permissions=("client",)),
    )

    assert root.network.config.queues == ("child",)


def test_equal_exposure_of_one_endpoint_does_not_conflict(tmp_path: Path) -> None:
    root = _root(
        tmp_path,
        _child(tmp_path, _contribution()),
        _network(expose=(ContributedStack.status,)),
    )

    assert len(root.network.config.expose) == 1


def test_contribution_is_validated_by_the_network_that_receives_it(tmp_path: Path) -> None:
    child = _child(tmp_path, _contribution())

    with pytest.raises(NetworkConfigError, match="claim_permissions"):
        _root(tmp_path, child, _network(claim_permissions=()))


def test_two_children_contribute_to_one_root(tmp_path: Path) -> None:
    class SecondRecord(BaseModel):
        __tablename__ = "second_contributed_records"
        title: str

    second = Stackemic(
        "second-child",
        stacks=[Stack(SecondRecord)],
        database=SQLite(str(tmp_path / "second.db")),
        network_contribution=NetworkContribution(labels=("cpu",)),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )
    root = Stackemic(
        "two-children-root",
        stacks=[Stack(RootRecord)],
        apps=[_child(tmp_path, _contribution()), second],
        apps_modes={"contributing-child": "merge", "second-child": "merge"},
        database=SQLite(str(tmp_path / "root.db")),
        network=_network(),
        jobs=JobsConfig(),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )

    assert set(root.network.config.labels) == {"gpu", "cpu"}


class _Admission:
    def admit(self, offer: Any) -> bool:
        return True

    def release(self, offer: Any, outcome: str) -> None:
        return None


def _policy_child(
    tmp_path: Path, name: str, stack: type, admission: Any = None, **options: Any
) -> Stackemic:
    return Stackemic(
        name,
        stacks=[stack],
        database=SQLite(str(tmp_path / f"{name}.db")),
        network_contribution=NetworkContribution(admission=admission),
        jobs=JobsConfig(),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
        **options,
    )


def _admissions_by_application(app: Stackemic) -> dict[str | None, Any]:
    return {
        spec.application_id: app.jobs.policy_of(spec.id).admission
        for spec in app.jobs._registry.all()
    }


def _policy_root(tmp_path: Path, children: list[Stackemic], network: Network) -> Stackemic:
    return Stackemic(
        "policy-root",
        stacks=[Stack(RootRecord)],
        apps=children,
        apps_modes={child.name: "merge" for child in children},
        database=SQLite(str(tmp_path / "policy-root.db")),
        network=network,
        jobs=JobsConfig(),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )


def test_each_merged_application_keeps_its_own_admission(tmp_path: Path) -> None:
    alpha, beta = _Admission(), _Admission()
    root = _policy_root(
        tmp_path,
        [
            _policy_child(tmp_path, "alpha", AlphaProbe, alpha),
            _policy_child(tmp_path, "beta", BetaProbe, beta),
        ],
        _network(queues=("runner",)),
    )

    assert _admissions_by_application(root) == {"alpha": alpha, "beta": beta}


@pytest.mark.parametrize("inner_has_one", [True, False], ids=["own", "of_middle"])
def test_a_nested_stack_keeps_the_policy_of_the_innermost_application_that_has_one(
    inner_has_one: bool,
) -> None:
    # Bound directly: a boot of three merged applications does not work.
    inner_stack = type("InnerStack", (), {"_stack_scope_id": "inner-scope"})
    middle_stack = type("MiddleStack", (), {"_stack_scope_id": "middle-scope"})
    inner, middle_policy = _Admission(), _Admission()
    stacks = (middle_stack, inner_stack)
    middle = SimpleNamespace(
        runtime_state=SimpleNamespace(composition=SimpleNamespace(stacks=stacks)),
        public_names=PublicNames((stack, "") for stack in stacks),
        _stack_job_policies={"inner-scope": JobPolicy(admission=inner)} if inner_has_one else {},
        _contributed_job_policy=JobPolicy(admission=middle_policy),
    )
    root = SimpleNamespace()

    bind_application_registry(
        root, [ApplicationContribution("middle", "merge", middle, None, "")], stacks
    )

    assert root._stack_job_policies == {
        "middle-scope": JobPolicy(admission=middle_policy),
        "inner-scope": JobPolicy(admission=inner if inner_has_one else middle_policy),
    }


def test_an_application_without_an_admission_gets_the_one_of_the_root(tmp_path: Path) -> None:
    own, shared = _Admission(), _Admission()
    root = _policy_root(
        tmp_path,
        [
            _policy_child(tmp_path, "alpha", AlphaProbe, own),
            _policy_child(tmp_path, "beta", BetaProbe),
        ],
        _network(queues=("runner",), admission=shared),
    )

    assert _admissions_by_application(root) == {"alpha": own, "beta": shared}


def test_an_admission_alone_still_needs_a_root_network(tmp_path: Path) -> None:
    child = _policy_child(tmp_path, "alpha", AlphaProbe, _Admission())

    with pytest.raises(ValueError, match="network="):
        _root(tmp_path, child, None)


def test_a_child_admission_on_a_root_without_queues_names_the_child(tmp_path: Path) -> None:
    child = _policy_child(tmp_path, "alpha", AlphaProbe, _Admission())

    with pytest.raises(NetworkConfigError, match="alpha.*admission.*network.queues"):
        _root(tmp_path, child, _network())


def test_network_contribution_must_be_a_contribution(tmp_path: Path) -> None:
    with pytest.raises(NetworkConfigError, match="NetworkContribution"):
        Stackemic(
            "wrong-type",
            stacks=[Stack(RootRecord)],
            database=SQLite(str(tmp_path / "root.db")),
            network_contribution={"labels": ("gpu",)},  # type: ignore[arg-type]
            project_root=tmp_path,
            access=Access(permissions=("client", "runner")),
        )


def test_live_tables_merge_as_an_ordered_union() -> None:
    first = NetworkContribution(live=(ContributedRecord,))
    second = NetworkContribution(live=(RootRecord, ContributedRecord))
    merged = first.merged_with(second, owner="child")
    assert merged.live == (ContributedRecord, RootRecord)


def test_admin_written_models_merge() -> None:
    first = NetworkContribution(admin_written=(ContributedRecord,))
    second = NetworkContribution(admin_written=(RootRecord, ContributedRecord))
    merged = first.merged_with(second, owner="second")
    assert merged.admin_written == (ContributedRecord, RootRecord)
