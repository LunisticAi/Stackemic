"""Call one ``Control`` endpoint of the node in this container and print the JSON answer.

Usage: ``python /e2e/ctl.py <endpoint> [<json body>]``. Exit status 0 on success, 1 on an HTTP
error (the error body is printed), 3 when the node does not answer.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request


def main(argv: list[str]) -> int:
    endpoint = argv[1]
    body = argv[2] if len(argv) > 2 else "{}"
    request = urllib.request.Request(
        f"http://127.0.0.1:8000/e2e/{endpoint}",
        data=body.encode(),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            print(response.read().decode())
            return 0
    except urllib.error.HTTPError as error:
        print(error.read().decode())
        return 1
    except OSError as error:
        print(json.dumps({"error": "unreachable", "message": str(error)}))
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
