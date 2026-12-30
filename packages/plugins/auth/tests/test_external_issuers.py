"""A token of an external identity provider signs a user in on the routes of the app."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
import pytest
from sqlalchemy import Boolean, Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.plugins.auth import (
    Auth,
    AuthConfig,
    ExternalIssuer,
    JWTConfig,
    JWTProvider,
    VerifiedIdentity,
)
from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for

from tools.testing_identity_provider import IdentityProvider, identity_provider

SECRET = "local-only-secret-local-only-secret-1234"
JWT = JWTConfig(secret_key=SECRET)
AUDIENCE = "https://api.example.com"


class Person(BaseModel):
    __tablename__ = "external_issuer_people"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject: Mapped[str] = mapped_column(String(50), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


seen: list[VerifiedIdentity] = []


def person_of(identity: VerifiedIdentity) -> Person | None:
    seen.append(identity)
    return Session.execute(
        select(Person).where(Person.subject == identity.subject)
    ).scalar_one_or_none()


async def person_of_async(identity: VerifiedIdentity) -> Person | None:
    return person_of(identity)


class People(Stack(Person)):
    @GET("me", auth=True)
    def me(self) -> dict[str, str]:
        return {"subject": self.current_user.subject}

    @GET("open", auth=False)
    def open(self) -> dict[str, bool]:
        return {"ok": True}

    @POST("seed", auth=False)
    def seed(self) -> dict[str, bool]:
        Session.add(Person(id=1, subject="ada", is_active=True))
        Session.add(Person(id=2, subject="gone", is_active=False))
        Session.commit()
        return {"ok": True}


@pytest.fixture
def idp() -> Iterator[IdentityProvider]:
    seen.clear()
    with identity_provider() as provider:
        yield provider


def issuer_of(idp: IdentityProvider, **options: Any) -> ExternalIssuer:
    return ExternalIssuer(
        **{"issuer": idp.url, "audience": AUDIENCE, "jwks_uri": idp.jwks_uri, **options}
    )


def client_for(*issuers: ExternalIssuer, **config: Any) -> LifespanTestClient:
    config.setdefault("external_user", person_of)
    api = Stackemic(
        "external-issuers",
        stacks=[People],
        database=testing_database_for([People]),
        plugins=[Auth(AuthConfig(jwt=JWT, user_model=Person, external_issuers=issuers, **config))],
        adapters=[StarletteAdapter()],
    )
    return LifespanTestClient(api.app, raise_server_exceptions=False)


def get_me(client: Any, token: str) -> Any:
    return client.get("/external_issuer_people/me", headers={"Authorization": f"Bearer {token}"})


def seed(client: Any) -> None:
    assert client.post("/external_issuer_people/seed", json={}).status_code in (200, 201)


@pytest.mark.parametrize("external_user", [person_of, person_of_async])
def test_an_external_token_runs_a_route_as_the_mapped_user(
    idp: IdentityProvider, external_user: Any
) -> None:
    with client_for(issuer_of(idp), external_user=external_user) as client:
        seed(client)
        response = get_me(client, idp.token(AUDIENCE, scope="read write", azp="web"))
    assert (response.status_code, response.json()) == (200, {"subject": "ada"})
    assert (seen[-1].issuer, seen[-1].subject, seen[-1].client_id) == (idp.url, "ada", "web")
    assert seen[-1].scopes == ("read", "write")
    assert "eyJ" not in repr(seen[-1])


def test_tokens_of_the_application_still_work(idp: IdentityProvider) -> None:
    with client_for(issuer_of(idp)) as client:
        seed(client)
        own = JWTProvider(JWT).create_access_token({"sub": "1"}, token_version=0)
        assert get_me(client, own).status_code == 200
    assert (seen, idp.fetches) == ([], 0)


def test_unaccepted_tokens_are_refused(idp: IdentityProvider) -> None:
    now = int(datetime.now(timezone.utc).timestamp())
    with identity_provider() as stranger, client_for(issuer_of(idp)) as client:
        seed(client)
        stranger_key = stranger.token(AUDIENCE, iss=idp.url)
        shared_secret = jwt.encode(
            {"iss": idp.url, "aud": AUDIENCE, "sub": "ada", "exp": now + 60},
            SECRET,
            algorithm="HS256",
            headers={"kid": "key-1"},
        )
        unsigned = jwt.encode(
            {"iss": idp.url, "aud": AUDIENCE, "sub": "ada", "exp": now + 60}, "", algorithm="none"
        )
        refused = {
            "another audience": idp.token("https://other.example.com"),
            "no audience": idp.token(None),
            "another issuer": idp.token(AUDIENCE, iss="https://other.example.com"),
            "expired": idp.token(AUDIENCE, exp=now - 120),
            "no expiry": idp.token(AUDIENCE, exp=None),
            "no subject": idp.token(AUDIENCE, sub=None),
            "unknown subject": idp.token(AUDIENCE, subject="nobody"),
            "inactive user": idp.token(AUDIENCE, subject="gone"),
            "another key": stranger_key,
            "shared secret": shared_secret,
            "unsigned": unsigned,
            "malformed": "not.a.token",
        }
        results = {name: get_me(client, token).status_code for name, token in refused.items()}
        assert results == dict.fromkeys(refused, 403)
        assert get_me(client, idp.token(AUDIENCE)).status_code == 200


def test_each_issuer_checks_its_own_audience(idp: IdentityProvider) -> None:
    with identity_provider() as second:
        other = issuer_of(second, audience=["https://second.example.com", "second"])
        with client_for(issuer_of(idp), other) as client:
            seed(client)
            assert get_me(client, second.token("second")).status_code == 200
            assert get_me(client, second.token(AUDIENCE)).status_code == 403
            assert get_me(client, idp.token("second")).status_code == 403


def test_signing_keys_are_cached_and_follow_a_rotation(
    idp: IdentityProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.plugins.auth.providers import external

    monkeypatch.setattr(external, "_REFRESH_COOLDOWN", 0.0)
    with client_for(issuer_of(idp)) as client:
        seed(client)
        for _ in range(3):
            assert get_me(client, idp.token(AUDIENCE)).status_code == 200
        assert idp.fetches == 1
        old = idp.token(AUDIENCE)
        idp.rotate("key-2")
        assert get_me(client, idp.token(AUDIENCE)).status_code == 200
        assert idp.fetches == 2
        assert get_me(client, old).status_code == 403


def test_unknown_key_ids_do_not_flood_the_identity_provider(idp: IdentityProvider) -> None:
    with client_for(issuer_of(idp)) as client:
        seed(client)
        assert get_me(client, idp.token(AUDIENCE)).status_code == 200
        with identity_provider() as stranger:
            for number in range(10):
                stranger.rotate(f"unknown-{number}")
                token = stranger.token(AUDIENCE, iss=idp.url)
                assert get_me(client, token).status_code == 403
        assert idp.fetches == 1


def test_an_unreachable_identity_provider_is_a_503_and_not_a_refusal(
    idp: IdentityProvider,
) -> None:
    idp.available = False
    with client_for(issuer_of(idp)) as client:
        seed(client)
        for _ in range(3):
            response = get_me(client, idp.token(AUDIENCE))
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "identity_provider_unavailable"
            assert int(response.headers["retry-after"]) > 0
        # One failed fetch answers the calls of the next seconds.
        assert idp.fetches == 1
        own = JWTProvider(JWT).create_access_token({"sub": "1"}, token_version=0)
        assert get_me(client, own).status_code == 200


def test_cached_keys_work_while_the_identity_provider_is_down(
    idp: IdentityProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.plugins.auth.providers import external

    monkeypatch.setattr(external, "_REFRESH_COOLDOWN", 0.0)
    with client_for(issuer_of(idp)) as client:
        seed(client)
        good = idp.token(AUDIENCE)
        assert get_me(client, good).status_code == 200
        idp.available = False
        with identity_provider() as stranger:
            stranger.rotate("unknown")
            assert get_me(client, stranger.token(AUDIENCE, iss=idp.url)).status_code == 503
        assert get_me(client, good).status_code == 200


def test_the_key_fetch_does_not_block_the_event_loop(idp: IdentityProvider) -> None:
    from stackemic.databases.pool import mark_serving_loop
    from stackemic.plugins.auth.providers.external import ExternalTokenVerifier

    async def scenario() -> tuple[Any, int]:
        mark_serving_loop()
        verifier = ExternalTokenVerifier(issuer_of(idp))
        ticks = 0

        async def tick() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0)

        ticking = asyncio.create_task(tick())
        claims = await verifier.verify(idp.token(AUDIENCE))
        ticking.cancel()
        return claims, ticks

    claims, ticks = asyncio.run(scenario())
    assert claims is not None and claims["sub"] == "ada"
    assert ticks > 1


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"algorithm": "HS256"}, "public key"),
        ({"algorithm": "none"}, "public key"),
        ({"jwks_uri": "http://idp.example.com/jwks"}, "https"),
        ({"issuer": ""}, "issuer"),
        ({"audience": ""}, "audience"),
        ({"audience": []}, "audience"),
    ],
)
def test_unsafe_issuer_options_are_refused(options: dict[str, Any], message: str) -> None:
    values = {
        "issuer": "https://idp.example.com/",
        "audience": AUDIENCE,
        "jwks_uri": "https://idp.example.com/jwks",
    }
    with pytest.raises(ValueError, match=message):
        ExternalIssuer(**{**values, **options})


def test_issuer_settings_must_agree() -> None:
    issuer = ExternalIssuer(
        issuer="https://idp.example.com/",
        audience=AUDIENCE,
        jwks_uri="https://idp.example.com/jwks",
    )
    with pytest.raises(ValueError, match="external_user"):
        AuthConfig(jwt=JWT, user_model=Person, external_issuers=[issuer])
    with pytest.raises(ValueError, match="more than once"):
        AuthConfig(
            jwt=JWT, user_model=Person, external_user=person_of, external_issuers=[issuer, issuer]
        )
    with pytest.raises(ValueError, match="JWTConfig.issuer"):
        AuthConfig(
            jwt=JWTConfig(secret_key=SECRET, issuer=issuer.issuer),
            user_model=Person,
            external_user=person_of,
            external_issuers=[issuer],
        )
    with pytest.raises(TypeError, match="ExternalIssuer"):
        AuthConfig(
            jwt=JWT, user_model=Person, external_user=person_of, external_issuers=[issuer.issuer]
        )
    mapped = AuthConfig.from_mapping(
        {
            "jwt": {"secret_key": SECRET},
            "user_model": Person,
            "external_user": person_of,
            "external_issuers": [
                {
                    "issuer": issuer.issuer,
                    "audience": AUDIENCE,
                    "jwks_uri": issuer.jwks_uri,
                }
            ],
        }
    )
    assert mapped.external_issuers == (issuer,)


def test_a_small_clock_difference_is_accepted(idp: IdentityProvider) -> None:
    ahead = int((datetime.now(timezone.utc) + timedelta(seconds=10)).timestamp())
    with client_for(issuer_of(idp)) as client:
        seed(client)
        assert get_me(client, idp.token(AUDIENCE, iat=ahead)).status_code == 200
