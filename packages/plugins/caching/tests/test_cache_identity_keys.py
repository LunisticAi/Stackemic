from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest
from stackemic.core.context.endpoint import (
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.identity.ownership import EndpointOwnership
from stackemic.core.identity.tenancy import tenant_scope
from stackemic.plugins.caching import (
    Cache,
    InMemoryCache,
    generate_cache_key,
    generate_request_cache_key,
)


def test_function_cache_key_keeps_tenant_and_user_positional_arguments() -> None:
    def lookup(tenant_id: str, user_id: str) -> None:
        pass

    tenant_a = generate_cache_key("api", lookup, ("tenant-a", "user-1"), {})
    tenant_b = generate_cache_key("api", lookup, ("tenant-b", "user-1"), {})
    user_two = generate_cache_key("api", lookup, ("tenant-a", "user-2"), {})

    assert len({tenant_a, tenant_b, user_two}) == 3


def test_cache_key_skips_only_signature_confirmed_self_or_cls() -> None:
    class Service:
        def lookup(self, tenant_id: str) -> None:
            pass

    class ServiceRef:
        def __init__(self, name: str) -> None:
            self.name = name

        def __repr__(self) -> str:
            return f"ServiceRef({self.name})"

    def lookup(service: ServiceRef, tenant_id: str) -> None:
        pass

    method_first = generate_cache_key("api", Service.lookup, (Service(), "tenant-a"), {})
    method_second = generate_cache_key("api", Service.lookup, (Service(), "tenant-a"), {})
    service_a = generate_cache_key("api", lookup, (ServiceRef("a"), "tenant-a"), {})
    service_b = generate_cache_key("api", lookup, (ServiceRef("b"), "tenant-a"), {})

    assert method_first == method_second
    assert service_a != service_b


def test_authenticated_request_cache_requires_explicit_identity_variation() -> None:
    with pytest.raises(ValueError, match="vary_by"):
        generate_request_cache_key("/account", authenticated=True)


@pytest.mark.parametrize(
    "vary_by",
    [
        {"principal": ""},
        {"principal": None},
        {"principal": []},
    ],
)
def test_authenticated_request_cache_rejects_empty_identity_values(
    vary_by: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="vary_by"):
        generate_request_cache_key(
            "/account",
            authenticated=True,
            vary_by=vary_by,
        )


def test_request_cache_key_varies_by_principal_tenant_and_route_context() -> None:
    base = {
        "principal": "user-1",
        "tenant": "tenant-a",
        "route_context": "account-summary",
    }
    keys = {
        generate_request_cache_key("/account", authenticated=True, vary_by=base),
        generate_request_cache_key(
            "/account",
            authenticated=True,
            vary_by={**base, "principal": "user-2"},
        ),
        generate_request_cache_key(
            "/account",
            authenticated=True,
            vary_by={**base, "tenant": "tenant-b"},
        ),
        generate_request_cache_key(
            "/account",
            authenticated=True,
            vary_by={**base, "route_context": "billing-summary"},
        ),
    }

    assert len(keys) == 4


def test_request_cache_identity_serialization_has_no_delimiter_collisions() -> None:
    embedded_delimiter = generate_request_cache_key(
        "/account",
        authenticated=True,
        vary_by={"principal": "alice&tenant=admin"},
    )
    separate_fields = generate_request_cache_key(
        "/account",
        authenticated=True,
        vary_by={"principal": "alice", "tenant": "admin"},
    )

    assert embedded_delimiter != separate_fields


def test_request_cache_query_serialization_has_no_delimiter_collisions() -> None:
    embedded_delimiter = generate_request_cache_key(
        "/search",
        {"q": "alice&role=admin"},
    )
    separate_fields = generate_request_cache_key(
        "/search",
        {"q": "alice", "role": "admin"},
    )

    assert embedded_delimiter != separate_fields


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"principal": 1}, {"principal": "1"}),
        ({"principal": None}, {"principal": "None"}),
        (
            {"identity": {"principal": "alice,tenant:admin"}},
            {"identity": {"principal": "alice", "tenant": "admin"}},
        ),
    ],
)
def test_request_cache_identity_serialization_preserves_types_and_structure(
    first: dict[str, object],
    second: dict[str, object],
) -> None:
    first_key = generate_request_cache_key("/account", vary_by=first)
    second_key = generate_request_cache_key("/account", vary_by=second)

    assert first_key != second_key


def test_request_cache_identity_rejects_objects_without_stable_encoding() -> None:
    class AmbiguousIdentity:
        def __repr__(self) -> str:
            return "principal"

    with pytest.raises(TypeError, match="identity"):
        generate_request_cache_key(
            "/account",
            authenticated=True,
            vary_by={"principal": AmbiguousIdentity()},
        )


def test_request_cache_automatically_varies_by_trusted_tenant() -> None:
    with tenant_scope("tenant-a"):
        tenant_a = generate_request_cache_key("/records")
        with pytest.raises(ValueError, match="tenant"):
            generate_request_cache_key(
                "/records",
                vary_by={"tenant": "tenant-b"},
            )
    with tenant_scope("tenant-b"):
        tenant_b = generate_request_cache_key("/records")

    assert tenant_a != tenant_b


def test_authenticated_request_cache_requires_principal_even_with_tenant() -> None:
    with tenant_scope("tenant-a"), pytest.raises(ValueError, match="principal"):
        generate_request_cache_key(
            "/records",
            authenticated=True,
            vary_by={"route_context": "records"},
        )


def test_cached_decorator_varies_by_trusted_tenant_and_principal() -> None:
    cache = Cache(backend=InMemoryCache())
    calls: list[str] = []

    @cache.cached(key="profile")
    def profile() -> str:
        user = get_current_endpoint_context().current_user
        calls.append(user.id)
        return user.id

    from stackemic.core.context.endpoint import get_current_endpoint_context

    try:
        with tenant_scope("tenant-a"):
            set_current_endpoint_context(SimpleNamespace(current_user=SimpleNamespace(id="user-1")))
            assert profile() == "user-1"
            set_current_endpoint_context(SimpleNamespace(current_user=SimpleNamespace(id="user-2")))
            assert profile() == "user-2"
        with tenant_scope("tenant-b"):
            set_current_endpoint_context(SimpleNamespace(current_user=SimpleNamespace(id="user-1")))
            assert profile() == "user-1"
    finally:
        clear_current_endpoint_context()

    assert calls == ["user-1", "user-2", "user-1"]


def test_cache_identity_supports_uuid_principals() -> None:
    def profile() -> str:
        return "profile"

    principal = UUID("12345678-1234-5678-1234-567812345678")
    try:
        set_current_endpoint_context(SimpleNamespace(current_user=SimpleNamespace(id=principal)))
        first = generate_cache_key("api", profile, (), {})
        second = generate_cache_key("api", profile, (), {})
    finally:
        clear_current_endpoint_context()

    assert first == second


def test_cached_decorator_varies_by_project_application_and_endpoint_owner() -> None:
    def profile() -> str:
        return "profile"

    ownerships = (
        EndpointOwnership("first", "billing", "profile.get"),
        EndpointOwnership("second", "billing", "profile.get"),
        EndpointOwnership("first", "support", "profile.get"),
        EndpointOwnership("first", "billing", "profile.list"),
    )
    keys: set[str] = set()
    try:
        for ownership in ownerships:
            set_current_endpoint_context(SimpleNamespace(ownership=ownership, current_user=None))
            keys.add(generate_cache_key("api", profile, (), {}))
    finally:
        clear_current_endpoint_context()

    assert len(keys) == len(ownerships)


def test_cache_preflight_key_accepts_explicit_endpoint_ownership() -> None:
    cache = Cache(backend=InMemoryCache())
    ownership = EndpointOwnership(
        project_key="root-project",
        application_id="billing",
        endpoint_id="Invoices.summary",
        tenant_id="tenant-a",
        workspace_id="workspace-a",
        principal_id="user-a",
    )

    @cache.cached(key="summary")
    def summary(self) -> str:
        return "cached"

    try:
        set_current_endpoint_context(
            SimpleNamespace(ownership=ownership, current_user=SimpleNamespace(id="user-a"))
        )
        assert summary(object()) == "cached"
    finally:
        clear_current_endpoint_context()

    hit, value = summary._stackemic_preflight_cache_lookup({}, ownership=ownership)

    assert hit is True
    assert value == "cached"


def test_positional_delimiters_do_not_collide() -> None:
    def lookup(first: str, second: str) -> None:
        pass

    joined_in_first = generate_cache_key("api", lookup, ("a:b", "c"), {})
    joined_in_second = generate_cache_key("api", lookup, ("a", "b:c"), {})

    assert joined_in_first != joined_in_second


def test_types_do_not_collide() -> None:
    def lookup(value: object) -> None:
        pass

    text_value = generate_cache_key("api", lookup, ("1",), {})
    integer_value = generate_cache_key("api", lookup, (1,), {})

    assert text_value != integer_value


def test_template_values_are_quoted() -> None:
    def lookup(name: str) -> None:
        pass

    key = generate_cache_key("api", lookup, (), {"name": "a/b:c"}, key_template="item:{name}")

    assert key == "api:item:a%2Fb%3Ac"


def _keyed(*args, **kwargs) -> str:
    def target(*_args, **_kwargs) -> None:
        pass

    return generate_cache_key("api", target, args, kwargs)


def test_nested_list_items_are_tagged_so_joined_strings_do_not_collide() -> None:
    assert _keyed(["a,b"]) != _keyed(["a", "b"])


def test_nested_values_are_tagged_with_their_type() -> None:
    assert _keyed([1]) != _keyed(["1"])
    assert _keyed(1) != _keyed("1")
    assert _keyed(None) != _keyed("None")
    assert _keyed(True) != _keyed(1)


def test_dict_items_in_another_order_produce_the_same_key() -> None:
    assert _keyed({"a": 1, "b": [2, 3]}) == _keyed({"b": [2, 3], "a": 1})


def test_set_items_in_another_order_produce_the_same_key() -> None:
    assert _keyed({"x", "y", "z"}) == _keyed({"z", "y", "x"})


def test_request_query_values_are_tagged_with_their_type() -> None:
    assert generate_request_cache_key("/items", {"a": [1]}) != generate_request_cache_key(
        "/items", {"a": ["1"]}
    )
