FROM ghcr.io/astral-sh/uv:0.8.13@sha256:4de5495181a281bc744845b9579acf7b221d6791f99bcc211b9ec13f417c2853 AS uv

FROM python:3.12-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36

ARG STACKEMIC_RELEASE_VERSION
ARG STACKEMIC_RELEASE_REVISION
ARG SOURCE_DATE_EPOCH

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STACKEMIC_PRODUCTION_BASELINE_DATABASE="/var/lib/stackemic/production-baseline.sqlite3" \
    STACKEMIC_PRODUCTION_BASELINE_BACKUP_DIRECTORY="/var/backups/stackemic" \
    OTEL_SERVICE_VERSION=${STACKEMIC_RELEASE_VERSION} \
    PYTHONPATH="/app/examples/production_baseline/src" \
    PATH="/app/.venv/bin:${PATH}"

LABEL org.opencontainers.image.title="Stackemic production baseline" \
    org.opencontainers.image.source="https://github.com/LunisticAi/Stackemic" \
    org.opencontainers.image.licenses="MPL-2.0" \
    org.opencontainers.image.version=${STACKEMIC_RELEASE_VERSION} \
    org.opencontainers.image.revision=${STACKEMIC_RELEASE_REVISION}

WORKDIR /app

COPY --from=uv /uv /uvx /bin/

RUN test -n "${STACKEMIC_RELEASE_VERSION}" \
    && test -n "${STACKEMIC_RELEASE_REVISION}" \
    && test -n "${SOURCE_DATE_EPOCH}" \
    && groupadd --gid 10001 appgroup \
    && useradd --create-home --uid 10001 --gid 10001 --shell /bin/bash appuser \
    && mkdir -p /var/lib/stackemic /var/backups/stackemic \
    && chown 10001:10001 /app /var/lib/stackemic /var/backups/stackemic

COPY --chown=10001:10001 pyproject.toml uv.lock README.md /app/
COPY --chown=10001:10001 packages/ /app/packages/
COPY --chown=10001:10001 examples/ /app/examples/
COPY --chown=10001:10001 deploy/ /app/deploy/

USER appuser

# The image has no setup wizard (it needs setmyvibe) and no stdio relay (it needs Rust): a
# server uses neither.
RUN PYTHONHASHSEED=0 \
    TZ=UTC \
    UV_CONCURRENT_BUILDS=1 \
    UV_CONCURRENT_DOWNLOADS=1 \
    UV_CONCURRENT_INSTALLS=1 \
    UV_LINK_MODE=copy \
    uv sync --frozen --no-cache --all-packages --no-dev --no-editable \
        --no-install-package stackemic \
        --no-install-package setmyvibe \
        --no-install-package stackemic-fastmcp-relay \
        --extra starlette \
        --extra http \
        --extra async \
        --extra production \
    && find /app/.venv -path '*/site-packages/*.dist-info/uv_cache.json' -delete \
    && find /app/.venv -path '*/site-packages/*.dist-info/RECORD' \
        -exec sed -i '\|/uv_cache.json,|d' {} + \
    && rm -rf /home/appuser/.cache

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=6 \
    CMD ["python", "/app/deploy/container_healthcheck.py"]

EXPOSE 8000

ENTRYPOINT ["/bin/sh", "/app/deploy/entrypoint.sh"]
CMD ["uvicorn", "production_baseline.app:app", "--host", "0.0.0.0", "--port", "8000"]
