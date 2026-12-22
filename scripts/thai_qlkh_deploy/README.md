# QuanLyKhachHang (`thai-qlkh`) — Node 1 Deployment Kit

Ready-to-use Docker, Traefik, and bootstrap templates to deploy `QuanLyKhachHang` (5-file static HTML/CSS/vanilla JS SPA) on **Node 1 (`weamis-node1-core`, `100.97.250.41`)** without modifying the application code.

## Contents

| Path | Purpose |
| --- | --- |
| `site-template/Dockerfile` | `nginx:1.27-alpine` serving static files on port 80 |
| `site-template/nginx.conf` | Gzip, security headers, no-cache `index.html`, SPA fallback |
| `site-template/compose.yaml` | `thai-qlkh` container attached to external `proxy-nw` with healthcheck |
| `site-template/site/.gitkeep` | Drop-in folder for the 5 static files |
| `traefik/thai-qlkh.yml.template` | Dynamic Traefik router/service template for `/home/vietnh/apps/traefik/config/` |
| `setup-node1.sh` | Idempotent bootstrap script (checks tools, initializes repo, configures `gh`, renders Traefik config, optionally installs systemd units) |

## Architecture Notes

- **Zero backend / zero SQL database** right now: browser stores data in `IndexedDB` (`crm-hoc-thuat`, v1) and `localStorage` (`crm-form-drafts`). Data is per-browser/device; use the built-in JSON export/import backup (`Settings -> #exp / #imp`) to move data across devices.
- **No hardcoded secrets** in the app or in this kit. Optional AI calls in `app.js` run directly from the browser using user-entered keys (`anthropic-dangerous-direct-browser-access: true`, note hardcoded model `'claude-sonnet-5-5'` at `app.js:903`).
- Shared multi-device DB persistence can be added later as a separate feature.

## Step-by-Step Operator Guide

### 1. Confirm SSH Access & Existing Traefik Conventions

From your workstation (Tailscale active):

```bash
ssh vietnh@100.97.250.41
# Inspect existing Traefik dynamic configs to confirm exact entryPoints & certResolver names
ls -la /home/vietnh/apps/traefik/config/
cat /home/vietnh/apps/traefik/config/*.yml | grep -E 'entryPoints|certResolver' -A 1
docker network inspect proxy-nw --format '{{.Name}}'
```

### 2. Copy the Kit & Run `setup-node1.sh`

On Node 1 (inside your checkout of this repo):

```bash
chmod +x scripts/thai_qlkh_deploy/setup-node1.sh

# Dry run first
./scripts/thai_qlkh_deploy/setup-node1.sh \
  --subdomain thai.ducnq.io.vn \
  --entrypoint websecure \
  --cert-resolver letsencrypt \
  --repo-url https://github.com/thai-mini-hermes-bot/quan-ly-khach-hang.git \
  --dry-run

# Real run (add --install-systemd once ready to install monitor/MCP units)
./scripts/thai_qlkh_deploy/setup-node1.sh \
  --subdomain thai.ducnq.io.vn \
  --entrypoint websecure \
  --cert-resolver letsencrypt \
  --repo-url https://github.com/thai-mini-hermes-bot/quan-ly-khach-hang.git
```

### 3. Copy the 5 `QuanLyKhachHang` Static Files

Notice the nested folder on Windows: `C:\Users\ducnq\Downloads\QuanLyKhachHang\QuanLyKhachHang\`.

From PowerShell on Windows:

```powershell
$src = "C:\Users\ducnq\Downloads\QuanLyKhachHang\QuanLyKhachHang"
scp "$src\index.html" "$src\app.js" "$src\style.css" "$src\universities.js" "$src\icon.jpg" `
  vietnh@100.97.250.41:/home/vietnh/apps/thai-qlkh/site/
```

### 4. Authenticate `gh` & Push Baseline Commit

On Node 1 (as `vietnh`), sign in as `thai-mini-hermes-bot` (no tokens in git):

```bash
gh auth login --hostname github.com --git-protocol https
gh auth setup-git

cd /home/vietnh/apps/thai-qlkh
git add Dockerfile nginx.conf compose.yaml site/
git commit -m "chore: baseline QuanLyKhachHang static site and Docker config"
git push -u origin main
```

### 5. Build & Start Container

```bash
cd /home/vietnh/apps/thai-qlkh
docker compose up -d --build
docker ps --filter name=thai-qlkh
docker inspect thai-qlkh --format '{{.State.Health.Status}}'
```

### 6. Verify Live HTTPS

Confirm DNS has an `A` record (or wildcard) pointing `<SUBDOMAIN>` to Node 1's public IP / tunnel, then verify:

```bash
curl -fsSI https://<SUBDOMAIN>/
curl -fsS https://<SUBDOMAIN>/ | grep -i "<title>"
docker logs --tail 30 thai-qlkh
# If TLS fails, check Traefik logs:
docker logs --tail 50 traefik
```

### 7. Enable Uptime Monitor (Optional but Recommended)

```bash
./scripts/thai_qlkh_deploy/setup-node1.sh --install-systemd
sudo $EDITOR /etc/weai-uptime-monitor/targets.json   # replace placeholder subdomain
sudo $EDITOR /etc/weai-uptime-monitor/monitor.env    # set TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (and optional DISCORD_WEBHOOK_URL)

# Test alert delivery
sudo -u vietnh env ENV_FILE=/etc/weai-uptime-monitor/monitor.env \
  python3 /opt/weai-uptime-monitor/monitor.py --test-alert

# Start 2-minute timer
sudo systemctl enable --now weai-uptime-monitor.timer
systemctl list-timers weai-uptime-monitor.timer
```

## Rollback

```bash
cd /home/vietnh/apps/thai-qlkh
git log --oneline -n 5
git checkout <previous-commit> -- site/ Dockerfile nginx.conf compose.yaml
docker compose up -d --build
```
