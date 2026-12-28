"""Run the relay: stackemic-push-relay."""

from __future__ import annotations

import uvicorn

from .app import create_app
from .config import RelayConfig


def main() -> None:
    config = RelayConfig.from_environ()
    uvicorn.run(create_app(config), host=config.host, port=config.port, log_level="info")


if __name__ == "__main__":
    main()
