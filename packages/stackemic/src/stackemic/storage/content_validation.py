"""Bounded structural sniffing for uploaded content.

Upload admission verifies that stored bytes match the format declared by the
filename extension and the request MIME type. Signatures are matched against a
bounded prefix of at most ``CONTENT_SIGNATURE_BYTES`` (4096) bytes so
validation never reads a whole upload, and ``S3Storage.complete_upload``
re-verifies the same bound on the quarantined object so direct uploads get
identical admission decisions. MP4, WebM, and WAV add structural container
checks on top of prefix signatures; truncated files and oversized header
claims fail closed. Sniffing proves the container only: full decode and codec
validation is the consuming application's probe step.
"""

from __future__ import annotations

from dataclasses import dataclass

from .upload import UploadFile

_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
    "application/pdf": (b"%PDF",),
}

_EXTENSION_MIME: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".pdf": "application/pdf",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".wav": "audio/wav",
}

_BLOCKED_EXTENSIONS = {".svg", ".html", ".htm", ".xml", ".xhtml", ".js", ".mjs"}
_BLOCKED_MIME_TYPES = {
    "image/svg+xml",
    "text/html",
    "application/xhtml+xml",
    "application/xml",
    "text/xml",
    "application/javascript",
    "text/javascript",
}

# Structural sniffing bound shared with S3Storage.complete_upload: S3 reads the
# same prefix length, so local and direct uploads are admitted identically.
CONTENT_SIGNATURE_BYTES = 4096

# Brands accepted inside a bounded MP4 ftyp box, either as the major brand or
# as any compatible brand (4CC values, space-padded where shorter).
_MP4_BRANDS = (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ")
_WEBM_MAGIC = b"\x1a\x45\xdf\xa3"
_WEBM_DOC_TYPE_ID = 0x4282
_WEBM_DOC_TYPE = b"webm"


@dataclass(frozen=True)
class ContentValidationError(Exception):
    code: str
    message: str

    def __str__(self) -> str:
        return self.message


def supports_upload_content_validation(filename: str) -> bool:
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return suffix in _EXTENSION_MIME


def _detect_content_type(content: bytes) -> str | None:
    if content.startswith(b"RIFF") and len(content) >= 12:
        if content[8:12] == b"WEBP":
            return "image/webp"
        if content[8:12] == b"WAVE":
            return "audio/wav"

    for mime, signatures in _SIGNATURES.items():
        if mime == "image/webp":
            continue
        if any(content.startswith(signature) for signature in signatures):
            return mime
    if _sniff_mp4(content):
        return "video/mp4"
    if _sniff_webm(content):
        return "video/webm"
    return None


def _ebml_vint_width(content: bytes, offset: int) -> int | None:
    """Return the width of the EBML vint at ``offset``, or None when invalid.

    The width is encoded in leading zero bits of the first octet; an all-zero
    first octet (width > 8) and truncated vints fail closed.
    """
    if offset >= len(content):
        return None
    first = content[offset]
    if first == 0:
        return None
    width = 1
    mask = 0x80
    while not first & mask:
        mask >>= 1
        width += 1
    if offset + width > len(content):
        return None
    return width


def _ebml_vint_size(content: bytes, offset: int) -> tuple[int, int] | None:
    """Return the EBML vint value (length-marker stripped) and width."""
    width = _ebml_vint_width(content, offset)
    if width is None:
        return None
    value = int.from_bytes(content[offset : offset + width], "big")
    return value & ((1 << (7 * width)) - 1), width


def _sniff_mp4(content: bytes) -> bool:
    """Accept a bounded ftyp box carrying an accepted MP4 brand.

    The opening box must be a correctly sized ftyp box fully contained in the
    sniffed prefix: sizes below the mandatory major-brand/minor-version
    payload, beyond the prefix, or past the actual bytes fail closed. The
    accepted brand may be the major brand or any compatible brand.
    """
    if len(content) < 16 or content[4:8] != b"ftyp":
        return False
    box_size = int.from_bytes(content[0:4], "big")
    if box_size < 16 or box_size > len(content):
        return False
    if content[8:12] in _MP4_BRANDS:
        return True
    return any(content[i : i + 4] in _MP4_BRANDS for i in range(16, box_size - 3, 4))


def _sniff_webm(content: bytes) -> bool:
    """Accept a bounded EBML header whose DocType is exactly "webm".

    Bounded EBML header parsing walks the top-level header elements only;
    generic Matroska files (any other DocType), headers without a DocType,
    truncated headers, and oversized size claims fail closed.
    """
    if not content.startswith(_WEBM_MAGIC):
        return False
    header = _ebml_vint_size(content, 4)
    if header is None:
        return False
    header_size, header_width = header
    body_start = 4 + header_width
    body_end = body_start + header_size
    if body_end > len(content):
        return False
    offset = body_start
    while offset + 2 <= body_end:
        id_width = _ebml_vint_width(content, offset)
        if id_width is None:
            return False
        element_id = int.from_bytes(content[offset : offset + id_width], "big")
        offset += id_width
        size = _ebml_vint_size(content, offset)
        if size is None:
            return False
        element_size, size_width = size
        offset += size_width
        if element_id == _WEBM_DOC_TYPE_ID:
            if offset + element_size > body_end:
                return False
            return content[offset : offset + element_size] == _WEBM_DOC_TYPE
        offset += element_size
    return False


def validate_upload_content(file: UploadFile) -> None:
    if file.file is None:
        return

    ext = file.extension
    if ext in _BLOCKED_EXTENSIONS or file.content_type in _BLOCKED_MIME_TYPES:
        raise ContentValidationError(
            code="upload_content_unsupported",
            message=(f"Upload denied for extension '{ext}' and mime '{file.content_type}'"),
        )

    read_bytes = file.read_sync(CONTENT_SIGNATURE_BYTES)
    if not read_bytes:
        content = b""
    else:
        content = bytes(read_bytes)

    stream = getattr(file, "file", None)
    if stream is not None and hasattr(stream, "seek"):
        try:
            stream.seek(0)
        except (AttributeError, OSError):
            pass

    detected = _detect_content_type(content)
    expected = _EXTENSION_MIME.get(ext)
    if expected is None:
        raise ContentValidationError(
            code="upload_content_unsupported",
            message=f"Unsupported upload extension '{ext}'",
        )
    if detected != expected:
        raise ContentValidationError(
            code="upload_content_mismatch",
            message=f"Detected content '{detected}' does not match expected '{expected}'",
        )
    if file.content_type != expected:
        raise ContentValidationError(
            code="upload_mime_mismatch",
            message=f"Declared MIME '{file.content_type}' does not match expected '{expected}'",
        )
