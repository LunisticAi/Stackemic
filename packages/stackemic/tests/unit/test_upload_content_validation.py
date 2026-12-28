from __future__ import annotations

import pytest
from stackemic.storage import UploadPolicy
from stackemic.storage.content_validation import CONTENT_SIGNATURE_BYTES
from stackemic.storage.upload import UploadFile, validate_upload


def _policy() -> UploadPolicy:
    return UploadPolicy(
        max_bytes=1024 * 1024,
        allowed_types=("image/png", "image/jpeg", "application/pdf"),
        allowed_extensions=(".png", ".jpg", ".jpeg", ".pdf"),
    )


def _media_policy() -> UploadPolicy:
    return UploadPolicy(
        max_bytes=64 * 1024 * 1024,
        allowed_types=("video/mp4", "video/webm", "audio/wav"),
        allowed_extensions=(".mp4", ".webm", ".wav"),
    )


def _ftyp_box(
    major_brand: bytes = b"isom",
    compatible_brands: tuple[bytes, ...] = (b"isom", b"iso2", b"mp41"),
    declared_size: int | None = None,
) -> bytes:
    """Build a minimal ftyp box; declared_size overrides the size field."""
    body = major_brand + b"\x00\x00\x00\x00" + b"".join(compatible_brands)
    size = declared_size if declared_size is not None else len(body) + 8
    return size.to_bytes(4, "big") + b"ftyp" + body


def _wav_bytes(payload: bytes = b"\x00\x00") -> bytes:
    """Build a minimal RIFF/WAVE file with one PCM fmt chunk and a data chunk."""
    fmt = (
        b"fmt "
        + (16).to_bytes(4, "little")
        + b"\x01\x00\x01\x00\x40\x1f\x00\x00\x80\x3e\x00\x00\x02\x00\x10\x00"
    )
    data = b"data" + len(payload).to_bytes(4, "little") + payload
    body = b"WAVE" + fmt + data
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def test_spoofed_extension_rejected() -> None:
    file = UploadFile.from_bytes(b"%PDF-1.7\n", filename="x.png", content_type="image/png")
    try:
        validate_upload(file, _policy())
        assert False, "expected validation error"
    except ValueError as exc:
        assert "does not match expected" in str(exc)


def test_spoofed_mime_type_rejected() -> None:
    file = UploadFile.from_bytes(
        b"\x89PNG\r\n\x1a\nabc", filename="x.png", content_type="image/jpeg"
    )
    try:
        validate_upload(file, _policy())
        assert False, "expected validation error"
    except ValueError as exc:
        assert "Declared MIME" in str(exc)


def test_valid_matching_content_allowed() -> None:
    file = UploadFile.from_bytes(
        b"\x89PNG\r\n\x1a\nabc", filename="x.png", content_type="image/png"
    )
    validate_upload(file, _policy())


# --- Bounded media signature sniffing (MP4 / WebM / WAV) ---


def test_media_signature_prefix_bound_is_4096() -> None:
    assert CONTENT_SIGNATURE_BYTES == 4096


def test_mp4_with_standard_ftyp_brand_accepted() -> None:
    content = _ftyp_box() + b"\x00\x00\x00\x18mdat" + b"payload"
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    validate_upload(file, _media_policy())
    assert file.read_sync() == content


def test_mp4_accepts_known_compatible_brand_with_unlisted_major_brand() -> None:
    content = _ftyp_box(major_brand=b"iso5", compatible_brands=(b"mp42",))
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    validate_upload(file, _media_policy())


def test_mp4_accepts_m4v_brand() -> None:
    content = _ftyp_box(major_brand=b"M4V ", compatible_brands=(b"M4V ", b"mp42"))
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    validate_upload(file, _media_policy())


def test_mp4_with_unlisted_brands_rejected() -> None:
    content = _ftyp_box(major_brand=b"qt  ", compatible_brands=(b"qt  ",))
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_mp4_without_ftyp_box_rejected() -> None:
    file = UploadFile.from_bytes(b"\x00\x00\x00\x18moov" + b"payload", "clip.mp4", "video/mp4")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_mp4_oversized_ftyp_size_claim_rejected() -> None:
    content = _ftyp_box(declared_size=2000)
    assert len(content) < 2000
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_mp4_undersized_ftyp_box_rejected() -> None:
    content = _ftyp_box(declared_size=12)
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_mp4_truncated_ftyp_box_rejected() -> None:
    content = _ftyp_box()[:14]
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_mp4_sniffing_uses_only_bounded_prefix() -> None:
    content = _ftyp_box() + b"\x00" * 5000
    assert len(content) > CONTENT_SIGNATURE_BYTES
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    validate_upload(file, _media_policy())


def test_webm_with_doctype_webm_accepted() -> None:
    header = b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm"
    content = header + b"\x1d\x53\x80\x67" + b"\x00" * 500
    file = UploadFile.from_bytes(content, "clip.webm", "video/webm")
    validate_upload(file, _media_policy())


def test_webm_generic_matroska_doctype_rejected() -> None:
    content = b"\x1a\x45\xdf\xa3\x8b\x42\x82\x88matroska"
    file = UploadFile.from_bytes(content, "clip.webm", "video/webm")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_webm_missing_doctype_rejected() -> None:
    content = b"\x1a\x45\xdf\xa3\x84\x42\x86\x81\x01"
    file = UploadFile.from_bytes(content, "clip.webm", "video/webm")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_webm_oversized_header_claim_rejected() -> None:
    content = b"\x1a\x45\xdf\xa3\xc0\x42\x82\x84webm"
    file = UploadFile.from_bytes(content, "clip.webm", "video/webm")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_webm_truncated_ebml_header_rejected() -> None:
    content = b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm"[:-1]
    file = UploadFile.from_bytes(content, "clip.webm", "video/webm")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())


def test_wav_accepted() -> None:
    content = _wav_bytes(b"audio")
    file = UploadFile.from_bytes(content, "sound.wav", "audio/wav")
    validate_upload(file, _media_policy())
    assert file.read_sync() == content


def test_riff_containers_are_distinguished_across_formats() -> None:
    wav_as_webp = UploadFile.from_bytes(_wav_bytes(), "image.webp", "image/webp")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(wav_as_webp, UploadPolicy(max_bytes=1024, allowed_extensions=(".webp",)))

    webp_as_wav = UploadFile.from_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ", "sound.wav", "audio/wav")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(webp_as_wav, UploadPolicy(max_bytes=1024, allowed_extensions=(".wav",)))


def test_media_declared_mime_mismatch_rejected() -> None:
    content = _ftyp_box()
    file = UploadFile.from_bytes(content, "clip.mp4", "video/webm")
    with pytest.raises(ValueError, match="upload_mime_mismatch"):
        validate_upload(file, UploadPolicy(max_bytes=1024, allowed_extensions=(".mp4",)))


def test_media_stream_rewound_after_rejection() -> None:
    content = b"\x00\x00\x00\x18moov" + b"payload"
    file = UploadFile.from_bytes(content, "clip.mp4", "video/mp4")
    with pytest.raises(ValueError, match="upload_content_mismatch"):
        validate_upload(file, _media_policy())
    assert file.read_sync() == content
