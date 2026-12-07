#!/bin/sh
set -eu

ENV="${1:-dev}"
IMAGE_TAG="${2:-latest}"
ENV_FILE="${3:-/home/vietnh/apps/weai/envs/backend.${ENV}.env}"

PROJECT_NAME="weai-${ENV}"
APP_CONTAINER="${PROJECT_NAME}-app"
IMAGE_NAME="${IMAGE_NAME:-weai}"
DEPLOY_HOST="${WEAI_DEPLOY_SSH_HOST:-vietnh@100.80.32.100}"
REMOTE_APP_DIR="${WEAI_REMOTE_APP_DIR:-/home/vietnh/apps/weai}"

echo "=== [DEPLOY] Starting deployment for environment: ${ENV} with image tag: ${IMAGE_TAG} -> ${DEPLOY_HOST} ==="

command -v ssh >/dev/null 2>&1 || apk add --no-cache openssh-client gzip >/dev/null 2>&1 || true

SSH_OPTS="-o StrictHostKeyChecking=no -o BatchMode=yes"
mkdir -p /root/.ssh && chmod 700 /root/.ssh
if [ -n "${NODE2_SSH_KEY:-}" ]; then
  if [ -f "${NODE2_SSH_KEY}" ]; then
    cp "${NODE2_SSH_KEY}" /root/.ssh/id_node2
  else
    printf '%s\n' "${NODE2_SSH_KEY}" > /root/.ssh/id_node2
  fi
  chmod 600 /root/.ssh/id_node2
  SSH_OPTS="-i /root/.ssh/id_node2 ${SSH_OPTS}"
elif [ -f /root/.ssh/id_ed25519 ]; then
  SSH_OPTS="-i /root/.ssh/id_ed25519 ${SSH_OPTS}"
fi

remote_exec() {
  # shellcheck disable=SC2086
  ssh ${SSH_OPTS} "${DEPLOY_HOST}" "$@"
}

# 1. Sync compose files & env file (if present locally on runner host) to remote node
remote_exec "mkdir -p ${REMOTE_APP_DIR}/envs && chmod 700 ${REMOTE_APP_DIR}/envs"
cat compose.yaml | remote_exec "cat > ${REMOTE_APP_DIR}/compose.yaml"
if [ -f compose.sandbox.yaml ]; then
  cat compose.sandbox.yaml | remote_exec "cat > ${REMOTE_APP_DIR}/compose.sandbox.yaml"
fi
if [ -f "${ENV_FILE}" ]; then
  cat "${ENV_FILE}" | remote_exec "umask 077 && cat > ${ENV_FILE}"
fi

# 2. Stream built image from runner node -> target node
echo "=== [TRANSFER] Streaming ${IMAGE_NAME}:${IMAGE_TAG} -> ${DEPLOY_HOST} ==="
docker save "${IMAGE_NAME}:${IMAGE_TAG}" | gzip -1 | remote_exec "gunzip | docker load"

# 3. Capture previous tag for rollback
PREV_TAG=""
if remote_exec "docker ps -a --format '{{.Names}}' | grep -q '^${APP_CONTAINER}$'"; then
  PREV_TAG=$(remote_exec "docker inspect '${APP_CONTAINER}' --format '{{.Config.Image}}' | awk -F: '{print \$2}'")
  echo "Current active image tag on ${DEPLOY_HOST}: ${PREV_TAG}"
else
  echo "No existing container found for ${APP_CONTAINER} on ${DEPLOY_HOST}. Initial deployment."
fi

COMPOSE_FILES="-f ${REMOTE_APP_DIR}/compose.yaml"
if remote_exec "test -f ${REMOTE_APP_DIR}/compose.node2.${ENV}.yaml"; then
  COMPOSE_FILES="${COMPOSE_FILES} -f ${REMOTE_APP_DIR}/compose.node2.${ENV}.yaml"
fi

rollback() {
  echo "!!! [CRITICAL] Health check failed for ${PROJECT_NAME} on ${DEPLOY_HOST} !!!"
  if [ -n "${PREV_TAG}" ] && [ "${PREV_TAG}" != "${IMAGE_TAG}" ]; then
    echo "=== [ROLLBACK] Reverting to previous stable image tag: ${PREV_TAG} ==="
    remote_exec "cd ${REMOTE_APP_DIR} && COMPOSE_PROJECT_NAME='${PROJECT_NAME}' IMAGE_NAME='${IMAGE_NAME}' IMAGE_TAG='${PREV_TAG}' docker compose ${COMPOSE_FILES} -p '${PROJECT_NAME}' --env-file '${ENV_FILE}' up -d --no-build"
    echo "=== [ROLLBACK] Rollback command executed. ==="
  else
    echo "=== [ROLLBACK] No previous tag to revert to. ==="
  fi
  remote_exec "docker logs --tail 50 '${APP_CONTAINER}'" || true
  exit 1
}

echo "Executing remote docker compose up for ${PROJECT_NAME} on ${DEPLOY_HOST}..."
remote_exec "cd ${REMOTE_APP_DIR} && COMPOSE_PROJECT_NAME='${PROJECT_NAME}' IMAGE_NAME='${IMAGE_NAME}' IMAGE_TAG='${IMAGE_TAG}' docker compose ${COMPOSE_FILES} -p '${PROJECT_NAME}' --env-file '${ENV_FILE}' up -d --no-build"

echo "=== [VERIFY] Waiting for service ${APP_CONTAINER} on ${DEPLOY_HOST} to become healthy... ==="
MAX_WAIT=60
WAIT=0
HEALTHY=false

while [ $WAIT -lt $MAX_WAIT ]; do
  STATUS=$(remote_exec "docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' '${APP_CONTAINER}' 2>/dev/null || echo not_found")

  if [ "$STATUS" = "healthy" ]; then
    HEALTHY=true
    break
  fi

  if [ "$STATUS" = "running" ]; then
    HTTP_CODE=$(remote_exec "docker exec '${APP_CONTAINER}' python3 -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/health').getcode())\" 2>/dev/null || echo 000")
    if [ "$HTTP_CODE" = "200" ]; then
      HEALTHY=true
      break
    fi
  fi

  echo "Waiting for ${APP_CONTAINER} on ${DEPLOY_HOST} (current status: ${STATUS})... (${WAIT}s/${MAX_WAIT}s)"
  sleep 5
  WAIT=$((WAIT + 5))
done

if [ "$HEALTHY" = true ]; then
  echo "=== [SUCCESS] Deployment healthy! ${APP_CONTAINER} on ${DEPLOY_HOST} is up and responding on /health ==="
else
  rollback
fi
