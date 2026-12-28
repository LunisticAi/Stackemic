from stackemic_push_relay.config import RelayConfig


def test_environment_is_read(tmp_path) -> None:
    credentials = tmp_path / "c.txt"
    credentials.write_text("one\n\n two \n")
    config = RelayConfig.from_environ(
        {
            "PUSH_RELAY_CREDENTIALS_FILE": str(credentials),
            "APNS_KEY_FILE": "k.p8",
            "APNS_KEY_ID": "K",
            "APNS_TEAM_ID": "T",
            "APNS_PRODUCTION": "0",
            "PUSH_RELAY_PORT": "9000",
        }
    )
    assert config.credentials == ("one", "two")
    assert config.apns_enabled and not config.fcm_enabled and not config.webpush_enabled
    assert config.apns_production is False and config.port == 9000
