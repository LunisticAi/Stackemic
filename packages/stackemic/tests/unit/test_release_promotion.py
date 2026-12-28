from __future__ import annotations

import io
import json
from urllib.error import HTTPError, URLError

import pytest

import tools.check_release_promotion as promotion


@pytest.mark.parametrize(
    ("candidate", "current"),
    [
        ("v1.0.0", None),
        ("v1.0.0", "v1.0.0"),
        ("v1.0.1", "v1.0.0"),
        ("v1.10.0", "v1.9.99"),
        ("v2.0.0", "v1.99.99"),
    ],
)
def test_release_promotion_accepts_only_equal_or_newer_candidates(
    candidate: str,
    current: str | None,
) -> None:
    assert promotion.require_monotonic_promotion(candidate, current) == candidate


def test_delayed_older_release_cannot_move_latest_backward() -> None:
    current = promotion.require_monotonic_promotion("v2.1.0", "v2.0.0")

    with pytest.raises(promotion.ReleasePromotionError, match="older than current latest v2.1.0"):
        promotion.require_monotonic_promotion("v2.0.1", current)


@pytest.mark.parametrize("tag", ["2.0.0", "v2.0", "v2.0.0-rc.1", "v02.0.0"])
def test_release_promotion_rejects_noncanonical_tags(tag: str) -> None:
    with pytest.raises(promotion.ReleasePromotionError, match="invalid release tag"):
        promotion.require_monotonic_promotion(tag, None)


def test_current_latest_release_reads_published_github_pointer(monkeypatch) -> None:
    payload = json.dumps({"tag_name": "v3.4.5"}).encode()

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    def open_request(request, *, timeout):
        assert (
            request.full_url == "https://api.github.com/repos/LunisticAi/Stackemic/releases/latest"
        )
        assert request.headers["Authorization"] == "Bearer token"
        assert timeout == 30
        return Response(payload)

    monkeypatch.setattr(promotion, "urlopen", open_request)

    assert promotion.current_latest_release_tag("LunisticAi/Stackemic", "token") == "v3.4.5"


def test_current_latest_release_allows_first_promotion_on_404(monkeypatch) -> None:
    def no_release(request, *, timeout):
        raise HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO())

    monkeypatch.setattr(promotion, "urlopen", no_release)

    assert promotion.current_latest_release_tag("LunisticAi/Stackemic", "token") is None


def test_current_latest_release_fails_closed_on_api_error(monkeypatch) -> None:
    def unavailable(_request, *, timeout):
        raise URLError("network unavailable")

    monkeypatch.setattr(promotion, "urlopen", unavailable)

    with pytest.raises(
        promotion.ReleasePromotionError, match="could not read current latest release"
    ):
        promotion.current_latest_release_tag("LunisticAi/Stackemic", "token")
