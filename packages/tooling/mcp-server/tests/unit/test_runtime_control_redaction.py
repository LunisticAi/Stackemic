from __future__ import annotations

import time

import pytest
from stackemic_mcp.integrations.runtime_control import redact

FAKE = "FAKE"

SECRET_FORMS = [
    "DB_PASSWORD=FAKE",
    "AWS_SECRET_ACCESS_KEY=FAKE",
    "JWT_SECRET_KEY=FAKE",
    "OPENAI_API_KEY=FAKE",
    "GITHUB_TOKEN=FAKE",
    "{'secret_key': 'FAKE'}",
    '{"db_password": "FAKE"}',
    "postgresql+asyncpg://user:FAKE@host/db",
    "redis://:FAKE@host:6379",
    "https://user:FAKE@host/x",
    # Forms that already worked before the key-word patterns were widened.
    "api_key=FAKE",
    "access_token: FAKE",
    "client-secret=FAKE",
    "password=FAKE",
    "Authorization: Basic FAKE",
    "Bearer FAKE",
    "DATABASE_URL=postgres://user:FAKE@host/db",
    "postgres://user:FAKE@host/db",
    "upstream headers={'Authorization': 'Basic FAKE'}",
    "2026-01-01 INFO request Authorization: Basic FAKE",
    "Cookie: theme=dark; session=FAKE",
    "PGPASSWORD=FAKE",
    "DB_PASSWD=FAKE",
    "DB_PASS=FAKE",
    "dbPassword=FAKE",
    "apiKey: FAKE",
    "api key: FAKE",
    "{'refreshToken': 'FAKE'}",
    "API_KEYS=FAKE",
    "passwords=FAKE",
    "tokens: ['one', 'FAKE']",
    "AWS_ACCESS_KEY_ID=FAKE",
    "SMTP_CREDENTIALS=FAKE",
    "https://FAKE@github.com/x.git",
    r"{\"password\": \"FAKE\"}",
    "DB_PASSWORD=ab,FAKE;FAKE",
    'password="it\'sFAKE"',
    r'password="a\"FAKE"',
    "password: str = 'FAKE'",
    'password="FAKE without an end',
    "uvicorn app --password FAKE --port 80",
    "argv=['app', '--token', 'FAKE']",
    "headers=[(b'authorization', b'Basic FAKE')]",
    "password=SecretStr('a FAKE')",
    'password = b"a FAKE"',
    'password: str = """a FAKE"""',
    "password: my FAKE phrase",
    "passphrase: correct horse FAKE",
    "token: Token FAKE",
    # The key markers are in two parts, so that a secret scanner does not read a key in this file.
    'private_key="-----BEGIN PRIVATE ' + 'KEY-----\nFAKE\n-----END PRIVATE KEY-----"',
    "-----BEGIN RSA PRIVATE " + "KEY-----\nFAKE",
    "password: |\n  FAKE\n  FAKE",
    'secret="one\nFAKE"',
    "database url: FAKE",
    "db url: FAKE",
    "databaseurl=FAKE",
    "DBURL=FAKE",
    "privatekey=FAKE",
    "DB_PASSWORD2=FAKE",
    "secret2: FAKE",
    'Authorization: Digest username="a", response="FAKE"',
    'Authorization: "Basic" FAKE',
    '{"tokens": ["a]", "FAKE"], "x": 1}',
    r"{\"tokens\": [\"a]\", \"FAKE\"]}",
    "headers=[(b'x-api-key', b'FAKE'), (b'host', b'x')]",
    '[["x-auth-token", "FAKE"]]',
    'https://user:FA"FAKE@host/x',
    r"https://user:FA\FAKE@host/x",
    '"Cookie": theme=dark; session=FAKE',
    "signing_key=FAKE",
]

UNCHANGED = [
    "monkey=banana",
    "passwordless login",
    "tokenizer loaded",
    "http://localhost:8000/path",
    "secretary=Ada",
    "compass: north",
    "tests: 3, pass: 3",
    '{"key": "value", "keyboard": "de"}',
    '{"tokens":12,"error":"disk"}',
    "llm done input_tokens=512 output_tokens=33",
    "secret access denied",
    "run --verbose now",
    '{"url":"http://host","mail":"a@b"}',
    r"{\"url\":\"http://host\",\"mail\":\"a@b\"}",
]


@pytest.mark.parametrize("line", SECRET_FORMS)
def test_secret_value_is_redacted(line: str) -> None:
    result = redact(line)

    assert FAKE not in result


@pytest.mark.parametrize("line", UNCHANGED)
def test_ordinary_text_is_unchanged(line: str) -> None:
    assert redact(line) == line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            '{"url":"sqlite:///x.db","error":"disk full"}',
            '{"url":"[REDACTED]","error":"disk full"}',
        ),
        ('{"token":null,"error":"disk full"}', '{"[REDACTED],"error":"disk full"}'),
        ("{'tokens': ['a', 'b'], 'error': 'disk'}", "{'[REDACTED], 'error': 'disk'}"),
        ('{"password":"x","error":"disk full"}', '{"[REDACTED],"error":"disk full"}'),
        ("--password x --port 80", "[REDACTED] --port 80"),
        ("--password --port 80", "--password --port 80"),
        ("password: |\n  x\nport: 80", "[REDACTED]\nport: 80"),
    ],
)
def test_the_text_after_a_secret_stays(line: str, expected: str) -> None:
    assert redact(line) == expected


def test_token_count_text_is_not_required_to_stay_visible() -> None:
    # Hiding the count is allowed; the line must still be a string without a crash.
    assert isinstance(redact("token_count=12 tokens"), str)


def test_userinfo_redaction_keeps_the_host_and_path() -> None:
    result = redact("https://user:FAKE@host/x")

    assert result.endswith("@host/x")
    assert result.startswith("https://")


@pytest.mark.parametrize(
    "line",
    [
        "a" * 100_000,
        "a_" * 100_000,
        "a-" * 100_000,
        "a:" * 100_000,
        "x://" + "a:" * 50_000,
        "token_" * 40_000,
        "password-" * 25_000,
        "password=" * 25_000,
        "tokenPassword" * 20_000,
        "token" + " " * 200_000,
        "token" + "\\" * 200_000,
        'password="' + 'a\\"' * 60_000,
        "://" * 60_000,
        'password=\\"' * 20_000,
        'password="' * 20_000 + "\\",
        "password=[" * 20_000,
        "password=(\n" * 20_000,
        "--password " * 20_000,
        '\\"access_token\\": \\"x\\", ' * 10_000,
        "-----BEGIN PRIVATE KEY-----" * 8_000,
        "password: |\n x\n" * 12_000,
        "password=f(" * 20_000,
        "postgres://'" * 20_000,
    ],
)
def test_redaction_is_linear_on_long_lines(line: str) -> None:
    started = time.perf_counter()
    redact(line)
    elapsed = time.perf_counter() - started

    # Quadratic work takes minutes here; a slow runner with coverage needs almost a second.
    assert elapsed < 5
