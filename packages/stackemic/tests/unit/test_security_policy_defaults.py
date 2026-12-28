import pytest
from stackemic import GET, BaseModel, Stackemic
from stackemic.core.contracts.config import RouteOptions
from stackemic.core.stacks.stack import Stack
from stackemic.tooling.testing.helpers import testing_database_for


class Probe(BaseModel):
    __tablename__ = "security_defaults_probe"
    id: int

    @GET
    def status(self):
        return {"ok": True}


def test_route_options_defaults_are_strict():
    options = RouteOptions()
    assert options.strict_query is True
    assert options.strict_body is True


def test_stackemic_defaults_require_auth_and_validation():
    app = Stackemic(
        "policy-defaults", stacks=[Stack(Probe)], database=testing_database_for([Stack(Probe)])
    )

    auth = app.policy_defaults.get("auth", {})
    validation = app.policy_defaults.get("validation", {})

    assert auth.get("enabled") is True
    assert auth.get("required") is True
    assert validation.get("enabled") is True


def test_policy_defaults_use_deep_merge_with_mandatory_auth():
    app = Stackemic(
        "policy-defaults-merge",
        stacks=[Stack(Probe)],
        database=testing_database_for([Stack(Probe)]),
        policy_defaults={"auth": {"permissions": ["read:probe"]}},
    )

    auth = app.policy_defaults.get("auth", {})
    assert auth.get("enabled") is True
    assert auth.get("required") is True
    assert auth.get("permissions") == ["read:probe"]


def test_cors_disabled_by_default():
    app = Stackemic(
        "cors-default-off", stacks=[Stack(Probe)], database=testing_database_for([Stack(Probe)])
    )
    assert app.cors is False


def test_cors_wildcard_origin_is_rejected_when_enabled():
    with pytest.raises(ValueError, match="cannot contain '\\*'"):
        Stackemic(
            "cors-wildcard-forbidden",
            stacks=[Stack(Probe)],
            database=testing_database_for([Stack(Probe)]),
            cors={"allow_origins": ["*"]},
        )
