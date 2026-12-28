"""The relay contract: schema, examples and the checker agree."""

from __future__ import annotations

import json
from importlib import resources

import pytest
from stackemic.plugins.push.contract import KEYS, load_schema, validate_request
from stackemic.plugins.push.transports import PushMessage, RelayTransport

EXAMPLES = resources.files("stackemic.plugins.push") / "contract/examples"
REQUESTS = ("notify-apns", "notify-fcm", "clear-apns")


def example(name: str) -> dict:
    return json.loads((EXAMPLES / f"{name}.json").read_text())


@pytest.mark.parametrize("name", REQUESTS)
def test_every_request_example_passes(name) -> None:
    validate_request(example(name))


def test_the_schema_names_the_checker_fields() -> None:
    definition = load_schema()["$defs"]["PushRequest"]
    assert tuple(definition["required"]) == KEYS
    assert set(definition["properties"]) == set(KEYS)
    assert definition["additionalProperties"] is False


def test_a_body_built_by_the_relay_transport_passes() -> None:
    message = PushMessage("fcm", "token", b"\x01" * 120, "notify", "chat.42", 60, "high")
    validate_request(RelayTransport("https://relay.test", "c").body(message))


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"platform": "sms"},
        {"record": "not base64!"},
        {"collapse_key": "bad key"},
        {"ttl_seconds": -1},
        {"ttl_seconds": True},
        {"priority": "urgent"},
        {"topic": 5},
    ],
)
def test_a_body_that_breaks_the_contract_fails(change) -> None:
    with pytest.raises(ValueError):
        validate_request({**example("notify-apns"), **change})


def test_a_missing_key_fails_and_names_the_field() -> None:
    body = example("notify-apns")
    del body["kind"]
    with pytest.raises(ValueError, match="kind"):
        validate_request(body)


def test_the_answer_examples_follow_the_schema() -> None:
    answers = load_schema()["$defs"]["PushAnswer"]
    assert set(answers["properties"]) == {"reason", "detail"}
    assert example("answer-410")["reason"] == "gone"
    assert example("answer-400")["reason"] == "invalid"
    assert example("answer-202") == {}
