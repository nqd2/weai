#!/usr/bin/env bash
set -euo pipefail

# Idempotent bootstrap helper for Node 1 (weamis-node1-core, 100.97.250.41).
# Prepares:
#   - /home/vietnh/apps/thai-qlkh (Docker/Nginx static site template + git repo)
#   - /home/vietnh/apps/traefik/config/thai-qlkh.yml (from template, if --subdomain given)
#   - gh auth setup-git (only when gh is already authenticated)
#   - Optional systemd units for weai-uptime-monitor and node1-terminal-mcp
#
# Contains NO hardcoded secrets or tokens.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

APP_DIR="/home/vietnh/apps/thai-qlkh"
TRAEFIK_CONFIG_DIR="/home/vietnh/apps/traefik/config"
TRAEFIK_ENTRYPOINT="websecure"
TRAEFIK_CERT_RESOLVER="letsencrypt"
SUBDOMAIN=""
REPO_URL=""
FORCE_TRAEFIK=false
INSTALL_SYSTEMD=false
DRY_RUN=false
MONITOR_SRC="${REPO_ROOT}/scripts/uptime_monitor"
MONITOR_DEST="/opt/weai-uptime-monitor"
MONITOR_ETC="/etc/weai-uptime-monitor"
MCP_SRC="${REPO_ROOT}/scripts/node1_terminal_mcp"

usage() {
  cat <<'EOF'
Usage: setup-node1.sh [OPTIONS]

Options:
  --app-dir PATH              Target app directory (default: /home/vietnh/apps/thai-qlkh)
  --traefik-config-dir PATH   Traefik dynamic config dir (default: /home/vietnh/apps/traefik/config)
  --subdomain HOST            Public hostname for thai-qlkh (e.g. thai.ducnq.io.vn)
  --entrypoint NAME           Traefik HTTPS entrypoint (default: websecure)
  --cert-resolver NAME        Traefik certResolver (default: letsencrypt)
  --force-traefik             Overwrite existing thai-qlkh.yml if present
  --repo-url URL              Git remote origin URL for thai-qlkh repo
  --install-systemd           Install weai-uptime-monitor (and node1-terminal-mcp if present)
  --dry-run                   Print actions without modifying the filesystem
  -h, --help                  Show this help message
EOF
}

log() {
  printf '[setup-node1] %s\n' "$*"
}

warn() {
  printf '[setup-node1] WARN: %s\n' "$*" >&2
}

err() {
  printf '[setup-node1] ERROR: %s\n' "$*" >&2
}

run_cmd() {
  if [ "${DRY_RUN}" = true ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --app-dir)
      APP_DIR="$2"
      shift 2
      ;;
    --traefik-config-dir)
      TRAEFIK_CONFIG_DIR="$2"
      shift 2
      ;;
    --subdomain)
      SUBDOMAIN="$2"
      shift 2
      ;;
    --entrypoint)
      TRAEFIK_ENTRYPOINT="$2"
      shift 2
      ;;
    --cert-resolver)
      TRAEFIK_CERT_RESOLVER="$2"
      shift 2
      ;;
    --force-traefik)
      FORCE_TRAEFIK=true
      shift
      ;;
    --repo-url)
      REPO_URL="$2"
      shift 2
      ;;
    --install-systemd)
      INSTALL_SYSTEMD=true
      shift
      ;;
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      err "Unknown option: $1"
      usage
      exit 2
      ;;
  esac
done

validate_hostname() {
  local host="$1"
  if [[ ! "${host}" =~ ^[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?$ ]] || [[ "${host}" != *.* ]]; then
    err "Invalid subdomain hostname: '${host}'"
    exit 2
  fi
}

check_tools() {
  local missing=()
  for tool in git gh docker python3; do
    if command -v "${tool}" >/dev/null 2>&1; then
      log "Found ${tool}: $(command -v "${tool}")"
    else
      missing+=("${tool}")
    fi
  done

  if [ "${#missing[@]}" -gt 0 ]; then
    err "Missing required tools: ${missing[*]}"
    err "Install missing tools before re-running this script."
    exit 1
  fi

  if docker compose version >/dev/null 2>&1; then
    log "Docker Compose v2 OK: $(docker compose version --short 2>/dev/null || echo 'available')"
  else
    warn "Docker Compose v2 plugin ('docker compose') not detected."
  fi

  if docker network inspect proxy-nw >/dev/null 2>&1; then
    log "Docker network 'proxy-nw' exists."
  else
    warn "Docker network 'proxy-nw' does not exist (or current user lacks docker socket permission)."
    warn "Create it if needed after confirming Traefik setup: docker network create proxy-nw"
  fi
}

init_app_dir() {
  log "Initializing app directory: ${APP_DIR}"
  run_cmd mkdir -p "${APP_DIR}/site"

  for file in Dockerfile nginx.conf compose.yaml; do
    local src="${SCRIPT_DIR}/site-template/${file}"
    local dst="${APP_DIR}/${file}"
    if [ -e "${dst}" ]; then
      log "Keeping existing ${dst}"
    else
      log "Installing template ${dst}"
      run_cmd cp "${src}" "${dst}"
    fi
  done

  if [ ! -d "${APP_DIR}/.git" ]; then
    log "Initializing git repository on branch 'main' in ${APP_DIR}"
    run_cmd git -C "${APP_DIR}" init -b main
  else
    log "Git repository already initialized in ${APP_DIR}"
  fi

  if [ -n "${REPO_URL}" ]; then
    local existing_url=""
    existing_url="$(git -C "${APP_DIR}" remote get-url origin 2>/dev/null || true)"
    if [ -z "${existing_url}" ]; then
      log "Adding git remote 'origin' -> ${REPO_URL}"
      run_cmd git -C "${APP_DIR}" remote add origin "${REPO_URL}"
    elif [ "${existing_url}" != "${REPO_URL}" ]; then
      warn "Remote 'origin' already points to '${existing_url}' (requested '${REPO_URL}'); leaving unchanged."
    else
      log "Git remote 'origin' already configured."
    fi
  fi

  local missing_site_files=()
  for f in index.html app.js style.css universities.js icon.jpg; do
    if [ ! -f "${APP_DIR}/site/${f}" ]; then
      missing_site_files+=("${f}")
    fi
  done
  if [ "${#missing_site_files[@]}" -gt 0 ]; then
    warn "Missing static site files in ${APP_DIR}/site/: ${missing_site_files[*]}"
    warn "Copy the 5 files from QuanLyKhachHang\\QuanLyKhachHang\\ into ${APP_DIR}/site/ before building."
  else
    log "All 5 QuanLyKhachHang static files are present in ${APP_DIR}/site/."
  fi
}

configure_gh_git() {
  if gh auth status >/dev/null 2>&1; then
    log "gh CLI is authenticated; running 'gh auth setup-git'."
    run_cmd gh auth setup-git
  else
    warn "gh CLI is NOT authenticated."
    warn "Authenticate as the bot account (e.g. thai-mini-hermes-bot) with:"
    warn "  gh auth login --hostname github.com --git-protocol https"
    warn "Then re-run this script or run: gh auth setup-git"
  fi
}

render_traefik_config() {
  if [ -z "${SUBDOMAIN}" ]; then
    log "Skipping Traefik config generation (pass --subdomain <host> to generate)."
    return
  fi

  validate_hostname "${SUBDOMAIN}"
  local template="${SCRIPT_DIR}/traefik/thai-qlkh.yml.template"
  local target="${TRAEFIK_CONFIG_DIR}/thai-qlkh.yml"

  if [ ! -f "${template}" ]; then
    err "Traefik template not found: ${template}"
    exit 1
  fi

  if [ -f "${target}" ] && [ "${FORCE_TRAEFIK}" != true ]; then
    log "Keeping existing ${target} (use --force-traefik to overwrite)."
    return
  fi

  log "Writing Traefik dynamic config: ${target}"
  if [ "${DRY_RUN}" = true ]; then
    printf '[dry-run] render %s -> %s (host=%s, entryPoint=%s, certResolver=%s)\n' \
      "${template}" "${target}" "${SUBDOMAIN}" "${TRAEFIK_ENTRYPOINT}" "${TRAEFIK_CERT_RESOLVER}"
    return
  fi

  mkdir -p "${TRAEFIK_CONFIG_DIR}"
  python3 - "${template}" "${target}" "${SUBDOMAIN}" "${TRAEFIK_ENTRYPOINT}" "${TRAEFIK_CERT_RESOLVER}" <<'PY'
import pathlib, sys
template, target, host, entrypoint, resolver = sys.argv[1:6]
text = pathlib.Path(template).read_text(encoding="utf-8")
rendered = (
    text.replace("__THAI_SUBDOMAIN__", host)
        .replace("__TRAEFIK_ENTRYPOINT__", entrypoint)
        .replace("__TRAEFIK_CERT_RESOLVER__", resolver)
)
pathlib.Path(target).write_text(rendered, encoding="utf-8")
PY
}

install_uptime_monitor() {
  if [ ! -d "${MONITOR_SRC}" ]; then
    warn "Uptime monitor directory not found at ${MONITOR_SRC}; skipping."
    return
  fi

  local sudo_cmd=()
  if [ "${EUID}" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
      sudo_cmd=(sudo)
    else
      err "Root privileges or sudo required for --install-systemd."
      exit 1
    fi
  fi

  log "Installing weai-uptime-monitor into ${MONITOR_DEST} and ${MONITOR_ETC}"
  run_cmd "${sudo_cmd[@]}" install -d -m 755 "${MONITOR_DEST}"
  run_cmd "${sudo_cmd[@]}" install -m 755 "${MONITOR_SRC}/monitor.py" "${MONITOR_DEST}/monitor.py"

  run_cmd "${sudo_cmd[@]}" install -d -m 750 -o root -g vietnh "${MONITOR_ETC}"
  if [ ! -f "${MONITOR_ETC}/targets.json" ]; then
    run_cmd "${sudo_cmd[@]}" cp "${MONITOR_SRC}/targets.example.json" "${MONITOR_ETC}/targets.json"
    run_cmd "${sudo_cmd[@]}" chown root:vietnh "${MONITOR_ETC}/targets.json"
    run_cmd "${sudo_cmd[@]}" chmod 640 "${MONITOR_ETC}/targets.json"
    warn "Created ${MONITOR_ETC}/targets.json from example; update ông Thái's real subdomain."
  else
    log "Keeping existing ${MONITOR_ETC}/targets.json"
  fi

  if [ ! -f "${MONITOR_ETC}/monitor.env" ]; then
    run_cmd "${sudo_cmd[@]}" cp "${MONITOR_SRC}/.env.example" "${MONITOR_ETC}/monitor.env"
    run_cmd "${sudo_cmd[@]}" chown root:vietnh "${MONITOR_ETC}/monitor.env"
    run_cmd "${sudo_cmd[@]}" chmod 640 "${MONITOR_ETC}/monitor.env"
    warn "Created ${MONITOR_ETC}/monitor.env from example; fill in TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
  else
    log "Keeping existing ${MONITOR_ETC}/monitor.env"
  fi

  run_cmd "${sudo_cmd[@]}" cp "${MONITOR_SRC}/weai-uptime-monitor.service" /etc/systemd/system/weai-uptime-monitor.service
  run_cmd "${sudo_cmd[@]}" cp "${MONITOR_SRC}/weai-uptime-monitor.timer" /etc/systemd/system/weai-uptime-monitor.timer
  run_cmd "${sudo_cmd[@]}" systemctl daemon-reload

  if [ "${DRY_RUN}" != true ]; then
    if grep -qE '^TELEGRAM_BOT_TOKEN=.+' "${MONITOR_ETC}/monitor.env" 2>/dev/null \
      && grep -qE '^TELEGRAM_CHAT_ID=.+' "${MONITOR_ETC}/monitor.env" 2>/dev/null; then
      log "Telegram env vars detected; enabling weai-uptime-monitor.timer."
      "${sudo_cmd[@]}" systemctl enable --now weai-uptime-monitor.timer
    elif grep -qE '^DISCORD_WEBHOOK_URL=.+' "${MONITOR_ETC}/monitor.env" 2>/dev/null; then
      log "Discord webhook detected; enabling weai-uptime-monitor.timer."
      "${sudo_cmd[@]}" systemctl enable --now weai-uptime-monitor.timer
    else
      warn "No Telegram/Discord credentials configured in ${MONITOR_ETC}/monitor.env yet."
      warn "Timer installed but NOT started. After editing monitor.env, run:"
      warn "  sudo systemctl enable --now weai-uptime-monitor.timer"
    fi
  fi
}

install_node1_mcp_units() {
  if [ ! -d "${MCP_SRC}" ]; then
    log "No scripts/node1_terminal_mcp/ directory in this checkout; skipping MCP systemd install."
    return
  fi

  local units=()
  while IFS= read -r unit; do
    units+=("${unit}")
  done < <(find "${MCP_SRC}" -maxdepth 2 -name '*.service' | sort)

  if [ "${#units[@]}" -eq 0 ]; then
    log "No .service files found in ${MCP_SRC}; follow ${MCP_SRC}/README.md to install manually."
    return
  fi

  local sudo_cmd=()
  if [ "${EUID}" -ne 0 ]; then
    sudo_cmd=(sudo)
  fi

  for unit in "${units[@]}"; do
    local base
    base="$(basename "${unit}")"
    log "Installing systemd unit ${base} from ${MCP_SRC}"
    run_cmd "${sudo_cmd[@]}" cp "${unit}" "/etc/systemd/system/${base}"
  done
  run_cmd "${sudo_cmd[@]}" systemctl daemon-reload
  warn "MCP systemd unit(s) copied. Verify env file / auth token per ${MCP_SRC}/README.md before enabling."
}

main() {
  check_tools
  init_app_dir
  configure_gh_git
  render_traefik_config

  if [ "${INSTALL_SYSTEMD}" = true ]; then
    install_uptime_monitor
    install_node1_mcp_units
  else
    log "Skipping systemd installation (pass --install-systemd to install monitor/MCP units)."
  fi

  log "Bootstrap complete."
}

main
