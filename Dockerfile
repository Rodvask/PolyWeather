# syntax=docker/dockerfile:1.7

# Build the Python environment separately so the runtime image never contains
# uv, compilers, or the Rust toolchain used by NautilusTrader wheels.
FROM python:3.14-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY migrations ./migrations

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra docker --no-install-project

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra docker

# Build the React admin console. The output is served by FastAPI in the
# runtime image; it has no separate Node process.
FROM node:24-slim AS admin

WORKDIR /app/web/admin

COPY web/admin/package.json web/admin/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY web/admin ./
RUN npm run build

# Small static scheduler binary; copied into the runtime image.
FROM debian:bookworm-slim AS supercronic

ARG TARGETARCH
ARG SUPERCRONIC_VERSION=0.2.51

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    case "${TARGETARCH}" in \
        amd64) sha256=cc232108374e8e2b537045f2d5eaa1229f619db314c3ba6a14d38b35dc0aa123 ;; \
        arm64) sha256=4ae22576a78223d8ccdf5f3b3660a5cbb5288416bf0ca96afc4a36d195932b94 ;; \
        *) echo "unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL \
        "https://github.com/aptible/supercronic/releases/download/v${SUPERCRONIC_VERSION}/supercronic-linux-${TARGETARCH}" \
        -o /usr/local/bin/supercronic; \
    echo "${sha256}  /usr/local/bin/supercronic" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/supercronic

FROM python:3.14-slim AS runtime

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=UTC \
    HOME=/home/polyweather

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tini tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 polyweather \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/polyweather polyweather

WORKDIR /app

COPY --from=supercronic /usr/local/bin/supercronic /usr/local/bin/supercronic
COPY --from=builder --chown=polyweather:polyweather /app/.venv /app/.venv
COPY --chown=polyweather:polyweather src ./src
COPY --chown=polyweather:polyweather migrations ./migrations
COPY --chown=polyweather:polyweather scripts ./scripts
COPY --chown=polyweather:polyweather docs/forward-lock.json ./docs/forward-lock.json
COPY --chown=polyweather:polyweather docs/forward-lock-2026-11-14.json ./docs/forward-lock-2026-11-14.json
COPY --from=admin --chown=polyweather:polyweather /app/web/admin/dist /app/web/admin/dist
COPY --chown=polyweather:polyweather docker/supervisord.conf /etc/polyweather/supervisord.conf
COPY --chown=polyweather:polyweather docker/crontab /etc/polyweather/crontab
COPY --chown=polyweather:polyweather scripts/docker_entrypoint.sh /usr/local/bin/polyweather-entrypoint

RUN chmod 0755 /usr/local/bin/polyweather-entrypoint \
    && mkdir -p /app/artifacts /app/.runtime \
    && chown -R polyweather:polyweather /app/artifacts /app/.runtime \
    && ln -s /etc/polyweather/supervisord.conf /etc/supervisord.conf

USER polyweather

VOLUME ["/app/artifacts", "/app/.runtime"]

HEALTHCHECK --interval=30s --timeout=20s --start-period=5m --retries=3 \
    CMD ["python", "scripts/healthcheck.py", "--no-alert", "--json"]

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/polyweather-entrypoint"]
