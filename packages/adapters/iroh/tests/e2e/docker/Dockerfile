# One image for every node of the network end-to-end tests (see ../harness.py).
# Build context: the repository root.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:${PATH}" \
    PYTHONPATH="/e2e" \
    STACKEMIC_E2E_DATA="/data" \
    STACKEMIC_CACHE_DIR="/data/cache"

WORKDIR /app

COPY --from=uv /uv /uvx /bin/

RUN groupadd --gid 10001 appgroup \
    && useradd --create-home --uid 10001 --gid 10001 --shell /bin/sh appuser \
    && mkdir -p /data /e2e \
    && chown 10001:10001 /app /data /e2e

COPY --chown=10001:10001 pyproject.toml uv.lock README.md /app/
COPY --chown=10001:10001 packages/ /app/packages/

USER appuser

# The image has no setup wizard (it needs setmyvibe) and no stdio relay (it needs Rust): a
# server uses neither.
RUN uv sync --frozen --no-cache --all-packages --no-dev --no-editable \
        --no-install-package stackemic \
        --no-install-package setmyvibe \
        --no-install-package stackemic-fastmcp-relay \
    && rm -rf /home/appuser/.cache

COPY --chown=10001:10001 packages/adapters/iroh/tests/e2e/node_app.py /e2e/node_app.py
COPY --chown=10001:10001 packages/adapters/iroh/tests/e2e/docker/ctl.py /e2e/ctl.py
COPY --chown=10001:10001 packages/adapters/iroh/tests/e2e/docker/entrypoint.sh /e2e/entrypoint.sh

WORKDIR /e2e
VOLUME ["/data"]

ENTRYPOINT ["/bin/sh", "/e2e/entrypoint.sh"]
