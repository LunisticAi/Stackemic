from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, POST, BaseModel, DownloadFile, Stack
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app

CLIP_BYTES = bytes(range(256)) * 4


def _app(tmp_path: Path) -> tuple[Any, type[Any]]:
    clip = tmp_path / "render-42.bin"
    clip.write_bytes(CLIP_BYTES)
    (tmp_path / "target.txt").write_bytes(b"secret")
    (tmp_path / "link.mp4").symlink_to(tmp_path / "target.txt")

    class Renders(Stack(BaseModel)):
        __tablename__ = "file_download_renders"

        @GET("clip")
        def clip(self) -> DownloadFile:
            return DownloadFile.from_path(clip, filename="deck.mp4")

        @GET("inline")
        def inline(self) -> DownloadFile:
            return DownloadFile.from_path(clip, filename="deck.mp4", inline=True)

        @GET("clip-bytes")
        def clip_bytes(self) -> DownloadFile:
            return DownloadFile.from_bytes(CLIP_BYTES, filename="deck.mp4", inline=True)

        @GET("report")
        async def report(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"a,b\n1,2\n", filename="report.csv")

        @POST("export")
        def export(self, name: str) -> DownloadFile:
            return DownloadFile.from_bytes(name.encode(), filename="résumé final.txt")

        @GET("missing")
        def missing(self) -> DownloadFile:
            return DownloadFile.from_path(tmp_path / "gone.mp4")

        @GET("symlink")
        def symlink(self) -> DownloadFile:
            return DownloadFile.from_path(tmp_path / "link.mp4")

        @GET("wrong-value")
        def wrong_value(self) -> DownloadFile:
            return {"not": "a file"}  # type: ignore[return-value]

        @GET("undeclared")
        def undeclared(self) -> Any:
            return DownloadFile.from_bytes(b"x", filename="x.bin")

    return make_public_app("file-downloads", stacks=[Renders], prefix="/api"), Renders


def _client(tmp_path: Path) -> TestClient:
    app, _renders = _app(tmp_path)
    return TestClient(app.app, raise_server_exceptions=False)


def test_path_download_sends_bytes_media_type_and_attachment(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/api/file_download_renders/clip")

    assert response.status_code == 200
    assert response.content == CLIP_BYTES
    assert response.headers["content-type"] == "video/mp4"
    assert response.headers["content-disposition"] == 'attachment; filename="deck.mp4"'
    assert response.headers["content-length"] == str(len(CLIP_BYTES))
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["x-request-id"]


def test_path_download_serves_byte_ranges(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/api/file_download_renders/clip", headers={"Range": "bytes=10-19"})

    assert response.status_code == 206
    assert response.content == CLIP_BYTES[10:20]
    assert response.headers["content-range"] == f"bytes 10-19/{len(CLIP_BYTES)}"


def test_path_download_refuses_a_range_past_the_end(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get(
            "/api/file_download_renders/clip", headers={"Range": f"bytes={len(CLIP_BYTES)}-"}
        )

    assert response.status_code == 416
    assert response.headers["content-range"] == f"bytes */{len(CLIP_BYTES)}"


def test_path_download_answers_head_without_a_body(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.head("/api/file_download_renders/clip")

    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-length"] == str(len(CLIP_BYTES))
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-type"] == "video/mp4"


@pytest.mark.parametrize(
    ("header", "start", "end"),
    [("bytes=0-99", 0, 99), ("bytes=1000-", 1000, 1023), ("bytes=-24", 1000, 1023)],
)
def test_bytes_download_serves_one_byte_range(
    tmp_path: Path, header: str, start: int, end: int
) -> None:
    with _client(tmp_path) as client:
        response = client.get("/api/file_download_renders/clip-bytes", headers={"Range": header})

    assert response.status_code == 206
    assert response.content == CLIP_BYTES[start : end + 1]
    assert response.headers["content-range"] == f"bytes {start}-{end}/{len(CLIP_BYTES)}"
    assert response.headers["content-length"] == str(end - start + 1)
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-type"] == "video/mp4"


def test_bytes_download_refuses_a_range_past_the_end(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get(
            "/api/file_download_renders/clip-bytes", headers={"Range": "bytes=5000-"}
        )

    assert response.status_code == 416
    assert response.headers["content-range"] == f"bytes */{len(CLIP_BYTES)}"
    assert response.content == b""


@pytest.mark.parametrize("header", ["bytes=0-1,4-5", "items=0-1", "bytes=9-2", "bytes=x-"])
def test_bytes_download_sends_the_whole_body_for_a_range_it_does_not_serve(
    tmp_path: Path, header: str
) -> None:
    with _client(tmp_path) as client:
        response = client.get("/api/file_download_renders/clip-bytes", headers={"Range": header})

    assert response.status_code == 200
    assert response.content == CLIP_BYTES
    assert response.headers["accept-ranges"] == "bytes"


def test_bytes_download_answers_head_without_a_body(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.head("/api/file_download_renders/clip-bytes")

    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-length"] == str(len(CLIP_BYTES))
    assert response.headers["accept-ranges"] == "bytes"


def test_inline_download_sets_inline_disposition(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/api/file_download_renders/inline")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'inline; filename="deck.mp4"'


def test_bytes_download_guesses_media_type(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/api/file_download_renders/report")

    assert response.status_code == 200
    assert response.content == b"a,b\n1,2\n"
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="report.csv"'
    assert response.headers["content-length"] == "8"


def test_post_download_encodes_non_ascii_filenames(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.post("/api/file_download_renders/export", json={"name": "Ada"})

    assert response.status_code == 200
    assert response.content == b"Ada"
    assert response.headers["content-disposition"] == (
        "attachment; filename*=utf-8''r%C3%A9sum%C3%A9%20final.txt"
    )


@pytest.mark.parametrize("route", ["missing", "symlink"])
def test_unavailable_path_returns_not_found_error(tmp_path: Path, route: str) -> None:
    with _client(tmp_path) as client:
        response = client.get(f"/api/file_download_renders/{route}")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    detail = response.json()["detail"]
    assert detail["code"] == "download_file_not_found"
    assert str(tmp_path) not in response.text


@pytest.mark.parametrize("route", ["wrong-value", "undeclared"])
def test_return_value_must_match_the_declared_file_contract(tmp_path: Path, route: str) -> None:
    with _client(tmp_path) as client:
        response = client.get(f"/api/file_download_renders/{route}")

    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "internal_error"


def test_in_process_call_returns_the_download_file(tmp_path: Path) -> None:
    app, renders = _app(tmp_path)

    with TestClient(app.app, raise_server_exceptions=False):
        result = app._managed_execution.run_callable(renders.clip, {})

    assert isinstance(result, DownloadFile)
    assert result.filename == "deck.mp4"
    assert result.path == str(tmp_path / "render-42.bin")
