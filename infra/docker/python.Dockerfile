# syntax=docker/dockerfile:1
# API and worker images (targets: api, worker). Built from the lockfile only, so
# the same commit always produces the same dependency set.
#
# Air gapped builds: set IMAGE_REGISTRY to your mirror (with trailing slash),
# UV_IMAGE to the mirrored uv image, and UV_INDEX_URL to an internal PyPI proxy.
ARG IMAGE_REGISTRY=""
ARG UV_IMAGE="ghcr.io/astral-sh/uv:0.13.9"

FROM ${UV_IMAGE} AS uv

FROM ${IMAGE_REGISTRY}python:3.13.18-slim-trixie AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1

# ---------------------------------------------------------------- build stage
FROM base AS builder
COPY --from=uv /uv /usr/local/bin/uv
ARG UV_INDEX_URL=""
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_PROGRESS=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY packages/py packages/py
COPY apps/api apps/api
COPY apps/worker apps/worker
# --no-editable installs the workspace packages as wheels, so the runtime image
# needs only the virtual environment, not the source tree.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable \
      --package agentic-api --package agentic-worker

# -------------------------------------------------------------- runtime stage
FROM base AS runtime
# Non root, and group 0 with group permissions so the image also runs under
# OpenShift's arbitrary user ids (restricted SCC).
RUN useradd --uid 10001 --gid 0 --no-create-home --home-dir /app --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=builder --chown=10001:0 --chmod=g=u /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:${PATH}" \
    HOME=/tmp
USER 10001

FROM runtime AS api
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["uvicorn", "agentic_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--proxy-headers"]

FROM runtime AS worker
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-m", "agentic_worker", "--check"]
CMD ["python", "-m", "agentic_worker"]
