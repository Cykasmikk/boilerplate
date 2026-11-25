# syntax=docker/dockerfile:1
# Web image: static SPA served by unprivileged nginx, which also proxies /api to
# the API service so the browser sees a single origin.
ARG IMAGE_REGISTRY=""

FROM ${IMAGE_REGISTRY}node:26.13.1-trixie-slim AS build
ARG NPM_REGISTRY=""
ENV TURBO_TELEMETRY_DISABLED=1 DO_NOT_TRACK=1 CI=1
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi \
    && npm install --global pnpm@12.23.0
WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json ./
COPY packages/ts packages/ts
COPY apps/web apps/web
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile \
    && pnpm --filter @agentic/web run build

FROM ${IMAGE_REGISTRY}nginxinc/nginx-unprivileged:1.30.6-alpine-slim
# Security patches published after the base image was built: Alpine package
# updates, and nginx itself from nginx.org (the same vendor and signing key the
# base image uses). Drop the nginx pin once a base tag >= NGINX_VERSION exists.
# Air gapped builds: set NGINX_APK_REPO to a mirror of the nginx.org repository.
ARG NGINX_VERSION=1.30.8-r1
ARG NGINX_APK_REPO=""
USER root
RUN repo="${NGINX_APK_REPO:-https://nginx.org/packages/alpine/v$(cut -d. -f1,2 /etc/alpine-release)/main}" \
    && apk upgrade --no-cache \
    && apk add --no-cache --repository "$repo" "nginx=${NGINX_VERSION}"
# The image runs as uid 101 and listens on 8080; it also works with an
# arbitrary uid (OpenShift) because its writable paths are group writable.
USER 101
COPY infra/docker/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/apps/web/dist /usr/share/nginx/html
ENV API_UPSTREAM="http://api:8000"
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=6 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/nginx-health"]
