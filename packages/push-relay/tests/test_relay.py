"""The relay against mocked upstream platforms."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from stackemic_push_relay.app import create_app
from stackemic_push_relay.config import RelayConfig
from stackemic_push_relay.webpush import WebPush, _public, pinned
from starlette.testclient import TestClient

CREDENTIAL = "relay-credential-1"
RECORD = "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"


class Token:
    async def get(self) -> str:
        return "fcm-access-token"


class Upstream:
    def __init__(self, handler=None) -> None:
        self.requests: list[httpx.Request] = []
        self.handler = handler or (lambda request: httpx.Response(200, json={}))

    def factory(self):
        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.handler(request)

        return httpx.MockTransport(respond)


@pytest.fixture
def config(tmp_path: Path) -> RelayConfig:
    p8 = tmp_path / "AuthKey.p8"
    p8.write_bytes(
        ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    vapid = tmp_path / "vapid.key"
    vapid.write_text("AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA")
    return RelayConfig(
        credentials=(CREDENTIAL,),
        apns_key_file=str(p8),
        apns_key_id="KEY123",
        apns_team_id="TEAM123",
        apns_topic="app.example.chat",
        fcm_service_account_file="unused.json",
        fcm_project_id="demo",
        vapid_public_key="BPublicKey",
        vapid_private_key_file=str(vapid),
        vapid_subject="mailto:ops@example.test",
    )


def client(config: RelayConfig, upstream: Upstream) -> TestClient:
    app = create_app(config, transport_factory=upstream.factory, fcm_token=Token())
    return TestClient(app)


def body(**change) -> dict:
    base = {
        "platform": "apns",
        "endpoint": "device-token",
        "record": RECORD,
        "kind": "notify",
        "collapse_key": "chat.42",
        "ttl_seconds": 600,
        "priority": "high",
        "topic": None,
    }
    return {**base, **change}


def post(test: TestClient, payload: dict, credential: str | None = CREDENTIAL):
    headers = {} if credential is None else {"authorization": f"Bearer {credential}"}
    return test.post("/v1/push", json=payload, headers=headers)


def test_health_needs_no_credential(config) -> None:
    assert client(config, Upstream()).get("/v1/health").json() == {"ok": True}


@pytest.mark.parametrize("credential", [None, "wrong"])
def test_an_unknown_credential_is_refused(config, credential) -> None:
    upstream = Upstream()
    assert post(client(config, upstream), body(), credential).status_code == 401
    assert upstream.requests == []


def test_apns_notify_maps_headers_and_payload(config) -> None:
    upstream = Upstream()
    answer = post(client(config, upstream), body())
    assert answer.status_code == 202
    request = upstream.requests[0]
    assert str(request.url) == "https://api.push.apple.com/3/device/device-token"
    assert request.headers["apns-push-type"] == "alert"
    assert request.headers["apns-priority"] == "10"
    assert request.headers["apns-collapse-id"] == "chat.42"
    assert request.headers["apns-topic"] == "app.example.chat"
    assert request.headers["authorization"].startswith("bearer ")
    sent = json.loads(request.content)
    assert sent == {
        "aps": {"mutable-content": 1, "alert": {"title": "New notification"}},
        "v": 1,
        "c": RECORD,
    }


def test_apns_clear_is_a_background_push(config) -> None:
    upstream = Upstream()
    post(client(config, upstream), body(kind="clear", priority="normal", topic="other.topic"))
    request = upstream.requests[0]
    assert request.headers["apns-push-type"] == "background"
    assert request.headers["apns-priority"] == "5"
    assert request.headers["apns-topic"] == "other.topic"
    assert json.loads(request.content)["aps"] == {"content-available": 1}


@pytest.mark.parametrize(
    ("status", "payload", "expected", "reason"),
    [
        (410, {"reason": "Unregistered"}, 410, "gone"),
        (400, {"reason": "BadDeviceToken"}, 410, "gone"),
        (400, {"reason": "BadTopic"}, 400, "invalid"),
        (413, {}, 413, "invalid"),
        (403, {"reason": "InvalidProviderToken"}, 502, "invalid"),
    ],
)
def test_apns_errors_map_to_the_contract(config, status, payload, expected, reason) -> None:
    upstream = Upstream(lambda request: httpx.Response(status, json=payload))
    answer = post(client(config, upstream), body())
    assert answer.status_code == expected
    assert answer.json()["reason"] == reason


@pytest.mark.parametrize("status", [429, 500, 503])
def test_apns_throttle_and_outage_ask_for_a_retry(config, status) -> None:
    upstream = Upstream(lambda request: httpx.Response(status, headers={"retry-after": "7"}))
    answer = post(client(config, upstream), body())
    assert answer.status_code == 503 and answer.headers["retry-after"] == "7"


def test_a_network_error_asks_for_a_retry(config) -> None:
    def fail(request):
        raise httpx.ConnectError("down")

    answer = post(client(config, Upstream(fail)), body())
    assert answer.status_code == 503 and answer.headers["retry-after"] == "30"


def test_fcm_message_carries_the_record_as_data(config) -> None:
    upstream = Upstream()
    answer = post(
        client(config, upstream), body(platform="fcm", endpoint="fcm-token", priority="normal")
    )
    assert answer.status_code == 202
    request = upstream.requests[0]
    assert str(request.url) == "https://fcm.googleapis.com/v1/projects/demo/messages:send"
    assert request.headers["authorization"] == "Bearer fcm-access-token"
    message = json.loads(request.content)["message"]
    assert message["token"] == "fcm-token"
    assert message["data"] == {"v": "1", "c": RECORD, "kind": "notify", "tag": "chat.42"}
    assert message["android"] == {"priority": "NORMAL", "ttl": "600s", "collapse_key": "chat.42"}


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (404, {"error": {"status": "NOT_FOUND"}}, 410),
        (200, {}, 202),
        (400, {"error": {"status": "INVALID_ARGUMENT"}}, 400),
        (429, {"error": {"status": "RESOURCE_EXHAUSTED"}}, 503),
        (503, {}, 503),
        (401, {"error": {"status": "UNAUTHENTICATED"}}, 502),
    ],
)
def test_fcm_errors_map_to_the_contract(config, status, payload, expected) -> None:
    upstream = Upstream(lambda request: httpx.Response(status, json=payload))
    answer = post(client(config, upstream), body(platform="fcm", endpoint="fcm-token"))
    assert answer.status_code == expected


def test_webpush_posts_the_raw_record_with_vapid(config) -> None:
    upstream = Upstream(lambda request: httpx.Response(201))
    answer = post(
        client(config, upstream),
        body(platform="webpush", endpoint="https://push.example.test/abc"),
    )
    assert answer.status_code == 202
    request = upstream.requests[0]
    assert request.headers["content-encoding"] == "aes128gcm"
    assert request.headers["ttl"] == "600" and request.headers["urgency"] == "high"
    assert request.headers["authorization"].startswith("vapid t=")
    assert request.headers["authorization"].endswith(", k=BPublicKey")
    assert request.content and request.content[:16]


def test_webpush_gone_maps_to_410(config) -> None:
    upstream = Upstream(lambda request: httpx.Response(410))
    answer = post(
        client(config, upstream), body(platform="webpush", endpoint="https://p.example/x")
    )
    assert answer.status_code == 410


@pytest.mark.parametrize(
    "change",
    [
        {"platform": "sms"},
        {"kind": "ping"},
        {"collapse_key": "bad key"},
        {"extra": 1},
        {"ttl_seconds": -1},
    ],
)
def test_a_request_that_breaks_the_contract_is_invalid(config, change) -> None:
    upstream = Upstream()
    answer = post(client(config, upstream), body(**change))
    assert answer.status_code == 400 and answer.json()["reason"] == "invalid"
    assert upstream.requests == []


def test_an_oversized_record_is_413(config) -> None:
    answer = post(client(config, Upstream()), body(record="A" * 5465))
    assert answer.status_code == 413


def test_a_platform_that_is_not_configured_is_invalid(config) -> None:
    only = RelayConfig(credentials=(CREDENTIAL,))
    answer = post(client(only, Upstream()), body())
    assert answer.status_code == 400 and "not configured" in answer.json()["detail"]


def test_the_log_holds_no_secret(config, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    post(client(config, Upstream()), body(endpoint="very-secret-device-token"))
    logged = "\n".join(item.getMessage() for item in caplog.records)
    for secret in ("very-secret-device-token", RECORD, CREDENTIAL, "fcm-access-token"):
        assert secret not in logged
    assert "platform=apns" in logged


def test_the_request_examples_of_the_contract_pass_the_relay_checker() -> None:
    from importlib import resources

    from stackemic_push_relay.app import check_request

    folder = resources.files("stackemic.plugins.push") / "contract/examples"
    for name in ("notify-apns", "notify-fcm", "clear-apns"):
        assert check_request(json.loads((folder / f"{name}.json").read_text())) is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://push.example.test/abc",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data",
        "https://[::ffff:10.0.0.1]/x",
        "https://[64:ff9b::a9fe:a9fe]/x",
        "https://[64:ff9b::a00:1]/x",
        "https://[64:ff9b:1::a00:1]/x",
        "https://[::10.0.0.1]/x",
        "https://[::ffff:0:10.0.0.1]/x",
        "https://[fec0::1]/x",
        "https://1.1.1.1:1/\x01",
        "https://user:secret@push.example.test/abc",
        "https:///abc",
        "https://push.example.test:99999/abc",
        "https://münchen.example.test/abc",
    ],
)
def test_webpush_refuses_an_endpoint_that_is_not_a_public_https_address(
    config: RelayConfig, endpoint: str
) -> None:
    upstream = Upstream()

    answer = post(client(config, upstream), body(platform="webpush", endpoint=endpoint))

    assert answer.status_code == 400
    assert answer.json()["reason"] == "invalid"
    assert upstream.requests == []


def test_webpush_refuses_an_endpoint_with_half_a_character(config: RelayConfig) -> None:
    """JSON can carry a lone surrogate, which no address can contain."""

    upstream = Upstream()
    sent = json.dumps(body(platform="webpush", endpoint="https://push.example.test/\ud800"))

    answer = client(config, upstream).post(
        "/v1/push",
        content=sent,
        headers={"authorization": f"Bearer {CREDENTIAL}", "content-type": "application/json"},
    )

    assert answer.status_code == 400
    assert answer.json()["reason"] == "invalid"
    assert upstream.requests == []


def _resolver(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    def resolve(host: str, port: int, *args: object, **kwargs: object) -> list[tuple]:
        return [(2, 1, 6, "", (address, port)) for address in addresses]

    monkeypatch.setattr("socket.getaddrinfo", resolve)


def test_webpush_sends_to_the_address_that_it_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second lookup could give a private address, so the request names the checked one."""

    _resolver(monkeypatch, "93.184.216.34")

    url, host, extensions = asyncio.run(pinned("https://push.example.test:8443/abc?x=1"))

    assert url == "https://93.184.216.34:8443/abc?x=1"
    assert host == "push.example.test:8443"
    assert extensions == {"sni_hostname": "push.example.test"}


def test_webpush_refuses_a_name_with_one_private_address(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolver(monkeypatch, "93.184.216.34", "10.0.0.8")

    with pytest.raises(ValueError, match="public"):
        asyncio.run(pinned("https://push.example.test/abc"))


def test_webpush_accepts_public_addresses() -> None:
    for address in ("1.1.1.1", "2606:4700:4700::1111", "64:ff9b::101:101"):
        assert _public(address), address


def test_webpush_refuses_a_record_that_is_not_base64(config: RelayConfig) -> None:
    upstream = Upstream()

    request = body(platform="webpush", endpoint="https://push.example.test/abc", record="A")

    assert post(client(config, upstream), request).status_code == 400
    assert upstream.requests == []


@pytest.fixture
def proxied(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """The URL and the client options of each Web Push request, behind an HTTPS proxy."""

    sent: list[tuple[str, dict]] = []

    class Client(httpx.AsyncClient):
        def __init__(self, **options) -> None:
            self.options = options
            super().__init__(transport=httpx.MockTransport(self.respond))

        def respond(self, request: httpx.Request) -> httpx.Response:
            sent.append((str(request.url), {**self.options, **request.extensions}))
            return httpx.Response(201)

    monkeypatch.setattr("stackemic_push_relay.webpush.httpx.AsyncClient", Client)
    monkeypatch.setenv("https_proxy", "http://proxy.example.test:3128")
    monkeypatch.setenv("no_proxy", "direct.example.test")
    return sent


def _send(config: RelayConfig, endpoint: str) -> int:
    request = body(platform="webpush", endpoint=endpoint)
    return asyncio.run(WebPush(config, lambda: None).send(request)).status


def test_webpush_keeps_the_name_for_a_proxy(config, proxied, monkeypatch) -> None:
    """The proxy opens the connection, and TLS checks the certificate against the name."""

    _resolver(monkeypatch, "93.184.216.34")

    assert _send(config, "https://push.example.test/abc") == 202
    assert _send(config, "https://direct.example.test/abc") == 202

    (through, first), (direct, second) = proxied
    assert through == "https://push.example.test/abc"
    assert first["proxy"] == "http://proxy.example.test:3128"
    assert "sni_hostname" not in first
    assert direct == "https://93.184.216.34/abc"
    assert second["proxy"] is None
    assert second["sni_hostname"] == "direct.example.test"


@pytest.mark.parametrize(
    ("ignored", "direct"),
    [
        ("other,push.example.test:8443", True),
        ("push.example.test:443", False),
        (".example.test", True),
        ("", False),
    ],
)
def test_webpush_reads_the_port_of_a_no_proxy_entry(
    config, proxied, monkeypatch, ignored: str, direct: bool
) -> None:
    _resolver(monkeypatch, "93.184.216.34")
    monkeypatch.setenv("no_proxy", ignored)

    assert _send(config, "https://push.example.test:8443/abc") == 202

    assert (proxied[0][1]["proxy"] is None) is direct


@pytest.mark.parametrize("endpoint", ["https://xn--/", "https://xn--a.test/"])
def test_webpush_refuses_an_invalid_international_name_behind_a_proxy(
    config, monkeypatch, endpoint: str
) -> None:
    def unknown(*args: object, **kwargs: object) -> list[tuple]:
        raise OSError("this host cannot look up the name")

    monkeypatch.setattr("socket.getaddrinfo", unknown)
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")

    assert _send(config, endpoint) == 400


def test_the_relay_uses_a_proxy_without_a_scheme(config, monkeypatch) -> None:
    """The real client gets the address, so a refused connection is the only failure."""

    _resolver(monkeypatch, "93.184.216.34")
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("https_proxy", "127.0.0.1:1")

    assert _send(config, "https://push.example.test/abc") == 503


def test_the_relay_refuses_an_unusable_proxy_at_startup(config, monkeypatch) -> None:
    monkeypatch.setenv("https_proxy", "ftp://user:secret@proxy.example.test")

    with pytest.raises(ValueError, match="cannot use the proxy of HTTPS_PROXY") as refused:
        WebPush(config, lambda: None)

    assert "secret" not in str(refused.value)


@pytest.mark.parametrize(
    ("status", "headers", "answer", "after"),
    [
        (201, {"Content-Encoding": "gzip"}, 202, None),
        (429, {"Retry-After": "\xb2"}, 503, "30"),
        (429, {"Retry-After": "9" * 5000}, 503, "30"),
        (429, {"Retry-After": "7"}, 503, "7"),
    ],
)
def test_a_bad_answer_of_the_push_service_is_no_server_error(
    config, status: int, headers: dict[str, str], answer: int, after: str | None
) -> None:
    raw = [(name.encode(), value.encode("latin-1")) for name, value in headers.items()]
    upstream = Upstream(
        lambda request: httpx.Response(status, headers=raw, stream=httpx.ByteStream(b"abc"))
    )

    result = post(
        client(config, upstream),
        body(platform="webpush", endpoint="https://push.example.test/abc"),
    )

    assert (result.status_code, result.headers.get("retry-after")) == (answer, after)


def test_webpush_checks_the_address_also_with_a_proxy(config, proxied, monkeypatch) -> None:
    _resolver(monkeypatch, "10.0.0.8")
    assert _send(config, "https://push.example.test/abc") == 400

    def unknown(*args: object, **kwargs: object) -> None:
        raise OSError("no DNS on this host")

    monkeypatch.setattr("socket.getaddrinfo", unknown)
    assert _send(config, "https://push.example.test/abc") == 202
    assert len(proxied) == 1
