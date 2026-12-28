#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from typing import Any


def probe_readiness(base_url: str, *, timeout: float = 3.0) -> bool:
    url = f"{base_url.rstrip('/')}/_stackemic/ready"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            if response.status != 200:
                return False
            payload: Any = json.load(response)
    except (OSError, TimeoutError, ValueError, urllib.error.URLError):
        return False
    return isinstance(payload, dict) and payload.get("ok") is True and payload.get("code") == "ok"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--timeout", type=float, default=3.0)
    args = parser.parse_args()
    return 0 if probe_readiness(args.base_url, timeout=args.timeout) else 1


if __name__ == "__main__":
    raise SystemExit(main())
