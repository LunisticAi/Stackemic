# File Uploads

Declare an `UploadFile` parameter to accept a file, and return a `DownloadFile` to send one back. `stackemic.storage` also checks uploads and stores objects in memory or S3.

Starlette and FastAPI use the same parser. OpenAPI describes an upload endpoint as a
`multipart/form-data` form.

| Surface | Endpoint with a required upload | Endpoint with an optional upload |
| --- | --- | --- |
| HTTP | Accepts the form | Accepts the form |
| MCP, CLI | Refused when you publish it | Published without the upload |
| WebMCP | No tool | |

Only an HTTP form can send a file.

## Upload a file and download it

The example needs `uv add 'stackemic[starlette]'` and `uv add --dev httpx`.

```python title="app.py"
from uuid import uuid4

from stackemic import GET, POST, BaseModel, DownloadFile, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError, ValidationError
from stackemic.schema import Mapped, String, mapped_column
from stackemic.storage import UploadFile, UploadPolicy, validate_upload

IMAGES = UploadPolicy(
    max_bytes=5 * 1024 * 1024,
    allowed_extensions=(".png", ".jpg"),
    allowed_types=("image/png", "image/jpeg"),
)

def check(file: UploadFile):
    try:
        validate_upload(file, IMAGES)  # a bare ValueError is a 500
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc  # 422

class Asset(Stack(BaseModel)):
    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    path: Mapped[str] = mapped_column(String(255))

    @POST(max_body_bytes=8 * 1024 * 1024)  # the default is 1 MiB
    async def upload(self, file: UploadFile):
        check(file)
        key = uuid4().hex  # a generated name: no clash, no forbidden character
        # Write the file before the row. A shared location requires this order.
        info = await self.files.write("data", f"uploads/{key}{file.extension}", file.file)
        Session.add(Asset(id=key, path=info.path))
        return {"id": key, "size": info.size}

    @GET("{asset_id}/download")
    def download(self, asset_id: str) -> DownloadFile:
        asset = Session.get(Asset, asset_id)
        if asset is None:
            raise NotFoundError("asset not found")
        return DownloadFile.from_path(self.files.path("data", asset.path))

api = Stackemic(
    "assets",
    stacks=[Asset],
    database=SQLite(),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="client.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

PNG = b"\x89PNG\r\n\x1a\n"

with LifespanTestClient(app) as client:
    stored = client.post("/api/assets/upload", files={"file": ("a.png", PNG, "image/png")})
    print(stored.status_code, stored.json())

    file = client.get(f"/api/assets/{stored.json()['id']}/download")
    print(file.status_code, file.headers["content-type"], file.content)

    refused = client.post("/api/assets/upload", files={"file": ("a.txt", b"hi", "text/plain")})
    print(refused.status_code, refused.json()["detail"]["message"])
```

`python client.py` prints, after the log (the `id` varies):

```text
201 {'id': '4e0a445439bf4c8a82773776284edb1a', 'size': 8}
200 image/png b'\x89PNG\r\n\x1a\n'
422 Invalid content type: text/plain. Allowed: image/png, image/jpeg
```

[Files](16-files.md) describes `self.files`; `write` replaces files.

## Accept several files and form fields

Type the parameter `list[UploadFile]`. Other parameters bind to the text fields of the same form. Add to `Asset`:

```python
@POST(max_body_bytes=8 * 1024 * 1024)
async def upload_many(self, files: list[UploadFile], album: str):
    for file in files:
        check(file)  # check all files before you save the first one
    saved = []
    for file in files:
        info = await self.files.write("data", f"bulk/{uuid4().hex}{file.extension}", file.file)
        saved.append({"name": file.filename, "size": info.size})
    return {"album": album, "files": saved}
```

```python
parts = [("files", ("a.png", PNG, "image/png")), ("files", ("b.png", PNG, "image/png"))]
print(client.post("/api/assets/upload_many", files=parts, data={"album": "trip"}).json())
```

```text
{'album': 'trip', 'files': [{'name': 'a.png', 'size': 8}, {'name': 'b.png', 'size': 8}]}
```

One part gives a one-item list; repeated parts keep their order. A rollback does not remove saved files.

## Refuse unsafe files

`validate_upload(file, policy)` checks the size, the MIME type, the extension, then the first bytes of the content.



| `UploadPolicy` field | Default | Effect |
| --- | --- | --- |
| `max_bytes` | required | Largest file |
| `allowed_types` | `()` (no filter) | Accepted MIME types |
| `allowed_extensions` | `()` (no filter) | Accepted extensions, with the dot, in lowercase |
| `chunk_size` | `1048576` | Bytes that a storage backend reads at a time |
| `allow_overwrite` | `False` | `False` makes a backend `save` refuse an existing key |



| Supported | Extensions |
| --- | --- |
| Images | `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp` |
| Documents | `.pdf` |
| Video | `.mp4` (brand `isom`, `iso2`, `mp41`, `mp42`, `avc1`, or `M4V `), `.webm` (DocType `webm`, not generic Matroska) |
| Audio | `.wav` |

A policy cannot widen this list: SVG, HTML, XML, JavaScript, and unknown extensions are rejected. Extension, MIME type, and bytes must agree. The check reads 4096 bytes at most and proves the container, not the codec.

## Return a file

Stored files have no route of their own. A `GET` or `POST` endpoint declared `-> DownloadFile` sends a binary body. It answers `200`, also on `POST`, unless `response_status` sets another 2xx. For bytes in memory, add to `Asset`:

```python
@GET("report")
def report(self) -> DownloadFile:
    return DownloadFile.from_bytes(b"id,path\n", filename="assets.csv")
```

```python
r = client.get("/api/assets/report", headers={"Range": "bytes=0-3"})
print(r.status_code, r.headers["content-range"], r.content)
```

```text
206 bytes 0-3/8 b'id,p'
```

`DownloadFile.from_path(path, filename=None, media_type=None, inline=False)` takes an absolute path; `from_bytes(content, filename=..., media_type=None, inline=False)`, bytes.

- `filename` defaults to the base name of the path. Separators and control characters are refused.
- `media_type` is guessed from `filename`, else `application/octet-stream`.
- `inline=True` sends `inline`, not `attachment`.

Never build a path from raw client input. For large S3 objects, return a `get_url` link instead.

| Request | Answer |
| --- | --- |
| No `Range` header | `200`, whole body, `Accept-Ranges: bytes` |
| `Range: bytes=0-99`, `bytes=1000-`, `bytes=-500` | `206`, those bytes, `Content-Range` |
| Range that starts past the end | `416`, `Content-Range: bytes */<size>` |
| Several ranges | Path: parts. Bytes: `200`, whole body |
| `HEAD` on a `GET` route | Headers only |

A file route cannot use `@STREAM`, `cache_ttl`, idempotency, or `204`. MCP, CLI, WebMCP, and `Network.expose` refuse it. OpenAPI shows `application/octet-stream`; the TypeScript client returns an `ArrayBuffer`.

## Store objects in memory or S3

A storage backend stores object keys, not local folders. `MemoryStorage` suits tests:

```python title="store.py"
import asyncio
from io import BytesIO

from stackemic.storage import MemoryStorage, UploadPolicy

async def main():
    storage = MemoryStorage(policy=UploadPolicy(max_bytes=10))
    stored = await storage.save("notes/a.txt", BytesIO(b"hello"), "text/plain")
    print(stored.key, stored.size, stored.url)
    print(await storage.get("notes/a.txt"), await storage.exists("notes/a.txt"))
    try:
        await storage.save("notes/a.txt", BytesIO(b"again"))
    except ValueError as exc:
        print(exc)
    print(await storage.delete("notes/a.txt"), await storage.get_url("notes/a.txt"))

asyncio.run(main())
```

```text
notes/a.txt 5 /memory/notes/a.txt
b'hello' True
File already exists and overwrite is disabled: notes/a.txt
True None
```

For S3, `uv add boto3`, build the storage once, and save in `upload` after `check(file)`:

```python
from stackemic.storage import S3Storage

s3 = S3Storage(bucket="my-bucket", region="eu-west-1", policy=IMAGES)
stored = await s3.save(f"images/{file.safe_filename}", file.file, file.content_type)
```



| `S3Storage` argument | Default | Effect |
| --- | --- | --- |
| `bucket`, `policy` | required | Target bucket and limits |
| `region` | `"us-east-1"` | AWS region |
| `access_key`, `secret_key` | `None` | Set both, else boto3 finds credentials |
| `endpoint_url` | `None` | S3-compatible service |
| `public_url` | `None` | Base of the returned `url` |
| `default_acl` | `"private"` | Object ACL. `"public-read"` returns public URLs |
| `connect_timeout`, `read_timeout` | `5.0`, `30.0` | Seconds |
| `max_attempts` | `3` | Attempts with standard retries |



`MemoryStorage(policy, base_url="/memory")` takes two arguments.

| Method | Result | S3 difference |
| --- | --- | --- |
| `save(key, data, content_type="application/octet-stream")` | `StoredFile(key, size, content_type, url, etag, metadata)` | Also `acl=`, `metadata=` |
| `get(key)` | Bytes, or `None` | |
| `delete(key)` | `True`, or `False` if missing | `True` also if missing |
| `exists(key)` | `bool` | |
| `get_url(key, expires=3600)` | URL, or `None` if missing | Presigned URL, no existence check. Also `response_content_type=`, `response_content_disposition=` |
| `list_files(prefix="")` | List of keys | `max_keys=1000` |
| `copy(source_key, dest_key)` | `True` | S3 only |
| `clear()`, `get_content_type(key)` | Sync test helpers | Memory only |

A custom backend implements `StorageBackend`: the first five methods.

## Let the client upload straight to S3

The upload stays in a private quarantine key until the server verifies it.

```text
get_upload_url ──▶ client POSTs to quarantine ──▶ complete_upload ──▶ key
```

Fragment: send `url` and `fields` unchanged.

```python
upload = await s3.get_upload_url("images/photo.png", "image/png", expires=3600)
async with httpx.AsyncClient() as http:
    sent = await http.post(
        upload["url"],
        data=upload["fields"],
        files={"file": ("photo.png", png_bytes, "image/png")},
    )
    sent.raise_for_status()
stored = await s3.complete_upload(upload["upload_key"])
```

- Direct uploads need a supported format and never replace a key, even with `allow_overwrite=True`.
- `complete_upload` checks size, type, and content like `validate_upload`. On failure it removes the quarantined object.
- If the client gives up, call `cancel_upload(upload_key)` instead.
- Schedule `cleanup_expired_uploads(max_age_seconds=86400, max_keys=1000)`, and add an S3 lifecycle rule for `.stackemic-quarantine/`.

## Read an `UploadFile`

| Member | Gives |
| --- | --- |
| `filename`, `content_type`, `size`, `headers`, `file` | Client data; `file` is the stream |
| `extension` | Lowercase, with the dot |
| `safe_filename` | No folders or NUL, 255 characters at most; `files.write` can still refuse it |
| `await read(size=-1)`, `read_sync(size=-1)`, `iter_chunks(chunk_size)` | Bytes, or chunks |
| `await rewind()`, `await close()` | Seek to the start, close |
| `is_image`, `is_video`, `is_audio` | A guess, not a content check |
| `from_bytes(content, filename, content_type=None)`, `from_path(path, filename=None, content_type=None)` | Build one, for tests |

## Limits and failures



| You see | Why | Do this |
| --- | --- | --- |
| `413` `payload_too_large` | The whole request body, all parts together, exceeds the limit (1 MiB) | Set `max_body_bytes` on the route or on `Stackemic` |
| `422` `missing_required_parameters` | A part or field is missing | Use the parameter name as the part name |
| `422` `invalid_form_data` | Malformed multipart body | Fix the client |
| `415` `unsupported_media_type` | URL-encoded form | Send `multipart/form-data` |
| `500` with `File too large`, `Invalid content type`, `Invalid file extension`, `upload_content_unsupported`, `upload_content_mismatch`, or `upload_mime_mismatch` | The `ValueError` of `validate_upload` is not caught | Raise `ValidationError`, as `check` does |
| `500` `file path contains a forbidden character: ':'` | `files.write` refused the name | Generate the name |
| `404` `download_file_not_found` | The path is missing, a folder, or a symbolic link. The transaction rolls back | Check the stored path |
| `500` on a file route | It returned another type, or `DownloadFile` without declaring it | Fix the annotation or the return |
| `ImportError: boto3 is required for S3 storage...` | boto3 is not installed | `uv add boto3` |
| `RuntimeError: s3_<operation>_failed:<key>` | S3 refused or timed out | Catch it and map it to your error |



Next: [Request Contracts](../04-basics/04-request-contracts.md) and [Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md).
