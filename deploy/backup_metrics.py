from __future__ import annotations

import argparse
import stat
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LOCATIONS = ("local", "offhost")


def _read_timestamp(path: Path, *, now: int) -> int | None:
    try:
        file_stat = path.lstat()
        if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
            return None
        timestamp = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if timestamp < 0 or timestamp > now + 60:
        return None
    return timestamp


def backup_is_fresh(
    timestamp_path: Path,
    *,
    now: int | None = None,
    max_age_seconds: int,
) -> bool:
    current = int(time.time()) if now is None else now
    timestamp = _read_timestamp(timestamp_path, now=current)
    return timestamp is not None and current - timestamp <= max_age_seconds


def render_metrics(state_directory: Path, *, now: int | None = None) -> str:
    current = int(time.time()) if now is None else now
    lines = [
        "# HELP stackemic_backup_last_verified_timestamp_seconds Unix time of latest verified backup.",
        "# TYPE stackemic_backup_last_verified_timestamp_seconds gauge",
        "# HELP stackemic_backup_age_seconds Age of latest verified backup in seconds.",
        "# TYPE stackemic_backup_age_seconds gauge",
    ]
    for location in LOCATIONS:
        timestamp = _read_timestamp(state_directory / f"{location}.timestamp", now=current)
        if timestamp is None:
            continue
        age = max(0, current - timestamp)
        labels = f'{{location="{location}"}}'
        lines.append(f"stackemic_backup_last_verified_timestamp_seconds{labels} {timestamp}")
        lines.append(f"stackemic_backup_age_seconds{labels} {age}")
    return "\n".join(lines) + "\n"


def _serve(state_directory: Path, host: str, port: int, max_age_seconds: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/metrics":
                payload = render_metrics(state_directory).encode()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            elif self.path == "/healthz":
                healthy = all(
                    backup_is_fresh(
                        state_directory / f"{location}.timestamp",
                        max_age_seconds=max_age_seconds,
                    )
                    for location in LOCATIONS
                )
                payload = ("ok\n" if healthy else "stale\n").encode()
                self.send_response(HTTPStatus.OK if healthy else HTTPStatus.SERVICE_UNAVAILABLE)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
            else:
                payload = b"not found\n"
                self.send_response(HTTPStatus.NOT_FOUND)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    HTTPServer((host, port), Handler).serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve verified backup age metrics.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve = subparsers.add_parser("serve")
    serve.add_argument("--state-directory", required=True, type=Path)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=9101, type=int)
    serve.add_argument("--max-age-seconds", default=780, type=int)
    check = subparsers.add_parser("check")
    check.add_argument("--timestamp", required=True, type=Path)
    check.add_argument("--max-age-seconds", default=780, type=int)
    args = parser.parse_args()
    if args.command == "check":
        return (
            0
            if backup_is_fresh(
                args.timestamp,
                max_age_seconds=args.max_age_seconds,
            )
            else 1
        )
    _serve(args.state_directory, args.host, args.port, args.max_age_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
