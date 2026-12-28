#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OCI_MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"


def manifest_digest(archive_path: Path) -> str:
    with tarfile.open(archive_path, "r") as archive:
        member = archive.getmember("index.json")
        extracted = archive.extractfile(member)
        if extracted is None:
            raise ValueError("OCI archive index.json is unreadable")
        index = json.load(extracted)
    manifests = [
        item
        for item in index.get("manifests", [])
        if item.get("mediaType") == OCI_MANIFEST_MEDIA_TYPE
    ]
    if len(manifests) != 1:
        raise ValueError("OCI index must contain exactly one OCI image manifest")
    digest = str(manifests[0].get("digest") or "")
    if not digest.startswith("sha256:") or len(digest) != 71:
        raise ValueError("OCI image manifest digest must be sha256")
    return digest


def _build(
    destination: Path,
    *,
    context: Path,
    dockerfile: Path,
    platform: str,
    version: str,
    revision: str,
    source_date_epoch: int,
) -> None:
    command = [
        "docker",
        "buildx",
        "build",
        "--no-cache",
        "--pull=false",
        "--provenance=false",
        "--sbom=false",
        "--platform",
        platform,
        "--build-arg",
        f"STACKEMIC_RELEASE_VERSION={version}",
        "--build-arg",
        f"STACKEMIC_RELEASE_REVISION={revision}",
        "--build-arg",
        f"SOURCE_DATE_EPOCH={source_date_epoch}",
        "--file",
        str(dockerfile),
        "--output",
        f"type=oci,dest={destination},rewrite-timestamp=true",
        str(context),
    ]
    subprocess.run(command, cwd=ROOT, check=True)


def verify(args: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="stackemic-reproducible-image-") as temporary:
        temporary_root = Path(temporary)
        archives = [temporary_root / "first.oci.tar", temporary_root / "second.oci.tar"]
        for archive in archives:
            _build(
                archive,
                context=args.context,
                dockerfile=args.dockerfile,
                platform=args.platform,
                version=args.version,
                revision=args.revision,
                source_date_epoch=args.source_date_epoch,
            )
        digests = [manifest_digest(archive) for archive in archives]
    if digests[0] != digests[1]:
        raise RuntimeError(
            f"clean-cache OCI manifest mismatch: first={digests[0]} second={digests[1]}"
        )
    return {
        "schema_version": 1,
        "manifest_digest": digests[0],
        "platform": args.platform,
        "release_version": args.version,
        "release_revision": args.revision,
        "source_date_epoch": args.source_date_epoch,
        "builds": 2,
        "no_cache": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--context", type=Path, default=ROOT)
    parser.add_argument("--dockerfile", type=Path, default=ROOT / "deploy/Dockerfile")
    parser.add_argument("--platform", default="linux/amd64")
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--source-date-epoch", required=True, type=int)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = verify(args)
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
