# syntax=docker/dockerfile:1
FROM node:22-alpine AS frontend
ARG VITE_WEAI_BACKEND_URL=""
ENV VITE_WEAI_BACKEND_URL=${VITE_WEAI_BACKEND_URL}
WORKDIR /src/packages/frontend
COPY packages/frontend/package.json packages/frontend/package-lock.json ./
RUN npm ci --ignore-scripts --force --fetch-retries=5 --fetch-retry-mintimeout=20000 --fetch-retry-maxtimeout=120000 --maxsockets=4
COPY packages/frontend/ ./
RUN npm run build

FROM node:22-bookworm-slim AS js-tools
WORKDIR /opt/agent-runtime-js
RUN npm install --no-audit --no-fund --omit=dev --no-save --fetch-retries=5 --fetch-retry-mintimeout=20000 --fetch-retry-maxtimeout=120000 --maxsockets=4 docx@9.15.2 pptxgenjs@4.0.1

FROM python:3.12-slim AS sandbox-runtime
ARG WEAI_RELEASE_VERSION=dev
ENV WEAI_RELEASE_VERSION=${WEAI_RELEASE_VERSION}
ENV UV_HTTP_TIMEOUT=180
COPY --from=ghcr.io/astral-sh/uv:0.12.20 /uv /uvx /bin/
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer libreoffice-calc libreoffice-impress \
    poppler-utils pandoc zip unzip libstdc++6 curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=js-tools /usr/local/bin/node /usr/local/bin/node
COPY --from=js-tools /opt/agent-runtime-js/node_modules /opt/agent-runtime-js/node_modules
WORKDIR /app/packages/backend
COPY packages/backend/pyproject.toml packages/backend/uv.lock packages/backend/README.md packages/backend/LICENSE* packages/backend/CHANGELOG.md ./
COPY packages/backend/requirements-agent-runtime.lock ./
RUN uv pip install --system --no-cache -r requirements-agent-runtime.lock
COPY packages/backend/weai ./weai
RUN chmod a+rx weai weai/agent_runtime && chmod -R a+rX weai/agent_runtime/skills
COPY scripts/check_release_manifest.py scripts/install_google_workspace_clis.py /app/scripts/
RUN python /app/scripts/check_release_manifest.py && \
    python /app/scripts/install_google_workspace_clis.py --dest /opt/google-workspace-cli/bin --manifest /app/packages/backend/weai/integrations/google_workspace/cli_manifest.json && \
    python /app/scripts/install_google_workspace_clis.py --dest /opt/google-workspace-cli/bin --manifest /app/packages/backend/weai/integrations/google_workspace/cli_manifest.json --verify-only
ENV PYTHONPATH="/app/packages/backend" \
    ENV=prod \
    DATA_DIR=/app/data \
    FRONTEND_BUILD_DIR=/app/packages/backend/weai/frontend \
    NODE_PATH=/opt/agent-runtime-js/node_modules \
    AGENT_RUNTIME_GOOGLE_CLI_DIR=/opt/google-workspace-cli/bin \
    PORT=8080 \
    PYTHONUNBUFFERED=1
RUN mkdir -p /app/data
FROM sandbox-runtime AS runtime
COPY --from=frontend /src/packages/frontend/build ./weai/frontend
EXPOSE 8080
CMD ["uvicorn", "weai.main:app", "--host", "0.0.0.0", "--port", "8080"]
