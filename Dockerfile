# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:python3.14-alpine AS builder

WORKDIR /src
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app

# The dependencies in a layer of their own: they change less often than the code
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable


FROM python:3.14-alpine

# tzdata for [tracking] timezone, ca-certificates to check HTTPS connections
RUN apk add --no-cache ca-certificates tzdata \
    && adduser -D -u 1000 rp \
    && install -d -o rp -g rp /data

COPY --from=builder /app /app
ENV PATH=/app/bin:$PATH PYTHONUNBUFFERED=1

USER rp
WORKDIR /data
VOLUME ["/data"]

HEALTHCHECK --interval=1m --timeout=10s --start-period=30s \
    CMD ["rp-track", "--config", "/data/radioparadise.toml", "--health"]

CMD ["rp-track", "--config", "/data/radioparadise.toml"]
