FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3

COPY --from=ghcr.io/astral-sh/uv:latest@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY packages/ ./packages/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package trove-core --package trove-perkeep

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libatomic1 \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 1990 trove \
    && useradd --uid 1990 --gid trove --create-home trove \
    && mkdir -p /var/lib/trove \
    && chown trove:trove /var/lib/trove

WORKDIR /var/lib/trove
USER trove
VOLUME ["/var/lib/trove"]

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD test -f /tmp/trove-perkeep-ready || exit 1

CMD ["trove-perkeep-runtime"]
