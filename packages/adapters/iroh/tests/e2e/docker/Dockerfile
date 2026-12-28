# One image for every node of the network end-to-end tests (see ../harness.py).
# Build context: the repository root.
FROM ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 AS uv

FROM python:3.14-slim@sha256:a2b82f3c48559aa0a8446d9af49826b6e2b2016f4cd2afabfe6013ec53729170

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
