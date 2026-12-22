# syntax=docker/dockerfile:1
FROM node:22-alpine AS frontend
ARG VITE_WEAI_BACKEND_URL=""
ARG NPM_MAX_SOCKETS=2
ARG FRONTEND_BUILD_MAX_OLD_SPACE_MB=8192
ENV VITE_WEAI_BACKEND_URL=${VITE_WEAI_BACKEND_URL}
WORKDIR /src/packages/frontend
COPY packages/frontend/package.json packages/frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm,sharing=locked \
    npm ci --ignore-scripts --force --prefer-offline --fetch-retries=5 --fetch-retry-mintimeout=20000 --fetch-retry-maxtimeout=120000 --maxsockets=${NPM_MAX_SOCKETS}
COPY packages/frontend/ ./
RUN npm run pyodide:fetch && npx svelte-kit sync && node --max-old-space-size=${FRONTEND_BUILD_MAX_OLD_SPACE_MB} node_modules/vite/bin/vite.js build

FROM node:22-bookworm-slim AS js-tools
ARG NPM_MAX_SOCKETS=2
WORKDIR /opt/agent-runtime-js
RUN --mount=type=cache,target=/root/.npm,sharing=locked \
    npm install --no-audit --no-fund --omit=dev --no-save --prefer-offline --fetch-retries=5 --fetch-retry-mintimeout=20000 --fetch-retry-maxtimeout=120000 --maxsockets=${NPM_MAX_SOCKETS} docx@9.15.2 pptxgenjs@4.0.1

FROM python:3.12-slim AS sandbox-runtime
ARG APT_DL_LIMIT_KBPS=3072
ARG UV_CONCURRENT_DOWNLOADS=2
ARG UV_CONCURRENT_INSTALLS=2
ARG UV_CONCURRENT_BUILDS=1
ARG GOOGLE_CLI_RATE_LIMIT_KBPS=3072
ENV UV_HTTP_TIMEOUT=180 \
    UV_CONCURRENT_DOWNLOADS=${UV_CONCURRENT_DOWNLOADS} \
    UV_CONCURRENT_INSTALLS=${UV_CONCURRENT_INSTALLS} \
    UV_CONCURRENT_BUILDS=${UV_CONCURRENT_BUILDS}
COPY --from=ghcr.io/astral-sh/uv:0.12.20 /uv /uvx /bin/
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    apt-get -o Acquire::http::Dl-Limit=${APT_DL_LIMIT_KBPS} \
            -o Acquire::https::Dl-Limit=${APT_DL_LIMIT_KBPS} \
            -o Acquire::Queue-Mode=host update && \
    apt-get -o Acquire::http::Dl-Limit=${APT_DL_LIMIT_KBPS} \
            -o Acquire::https::Dl-Limit=${APT_DL_LIMIT_KBPS} \
            -o Acquire::Queue-Mode=host install -y --no-install-recommends \
        libreoffice-writer libreoffice-calc libreoffice-impress \
        poppler-utils pandoc zip unzip libstdc++6 curl
COPY --from=js-tools /usr/local/bin/node /usr/local/bin/node
COPY --from=js-tools /opt/agent-runtime-js/node_modules /opt/agent-runtime-js/node_modules
WORKDIR /app/packages/backend
COPY packages/backend/requirements-agent-runtime.lock ./
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv pip install --system -r requirements-agent-runtime.lock
COPY scripts/install_google_workspace_clis.py /app/scripts/
COPY packages/backend/weai/integrations/google_workspace/cli_manifest.json /app/packages/backend/weai/integrations/google_workspace/cli_manifest.json
RUN python /app/scripts/install_google_workspace_clis.py --dest /opt/google-workspace-cli/bin --manifest /app/packages/backend/weai/integrations/google_workspace/cli_manifest.json --max-workers 1 --rate-limit-kbps ${GOOGLE_CLI_RATE_LIMIT_KBPS} && \
    python /app/scripts/install_google_workspace_clis.py --dest /opt/google-workspace-cli/bin --manifest /app/packages/backend/weai/integrations/google_workspace/cli_manifest.json --verify-only
COPY packages/backend/pyproject.toml packages/backend/uv.lock packages/backend/README.md packages/backend/LICENSE* packages/backend/CHANGELOG.md ./
COPY packages/harness/harness /app/packages/harness/harness
COPY packages/backend/weai ./weai
RUN chmod -R a+rX /app/packages/harness/harness && chmod a+rx weai weai/agent_runtime && chmod -R a+rX weai/agent_runtime/skills
COPY scripts/check_release_manifest.py /app/scripts/
COPY packages/frontend/package.json /app/packages/frontend/package.json
COPY packages/frontend/src/lib/components/common/BuildVersion.svelte /app/packages/frontend/src/lib/components/common/BuildVersion.svelte
ARG WEAI_RELEASE_VERSION=dev
ENV WEAI_RELEASE_VERSION=${WEAI_RELEASE_VERSION}
RUN python /app/scripts/check_release_manifest.py
ENV PYTHONPATH="/app/packages/backend:/app/packages/harness" \
    ENV=prod \
    DATA_DIR=/app/data \
    FRONTEND_BUILD_DIR=/app/packages/backend/weai/frontend \
    NODE_PATH=/opt/agent-runtime-js/node_modules \
    AGENT_RUNTIME_GOOGLE_CLI_DIR=/opt/google-workspace-cli/bin \
    PORT=8080 \
    PYTHONUNBUFFERED=1
RUN WEAI_SECRET_KEY=build-check-only python -c "import harness.plugins.a2ui.catalog, weai.utils.a2ui"
RUN mkdir -p /app/data
FROM sandbox-runtime AS runtime
COPY --from=frontend /src/packages/frontend/build ./weai/frontend
EXPOSE 8080
CMD ["uvicorn", "weai.main:app", "--host", "0.0.0.0", "--port", "8080"]
