# Node 1 Terminal MCP Server

A lightweight, standalone Python **Streamable HTTP MCP server** that runs directly on **Node 1** (`vietnh-ThinkCentre-M93p` / `weamis-node1-core`, Tailscale IP `100.97.250.41`) as user `vietnh`. It is built on `mcp==2.3.0` (`MCPServer`) so it is directly compatible with WeAI's `MCPClient` (`packages/backend/weai/utils/mcp/client.py`, which uses `mcp.client.streamable_http.streamable_http_client`).

## Why this exists

- Gives an authorized WeAI account (e.g., ông Thái) controlled shell/file/health-check access to `/home/vietnh/apps/thai-qlkh` on Node 1 over Tailscale.
- Enforces **fail-closed Bearer authentication** on every HTTP request.
- Enforces a **hard denylist** on core infrastructure (`traefik`, `cloudflared`, `weai-prod`/`weai-dev`, `/home/vietnh/apps/traefik`, `/home/vietnh/apps/cloudflared-local`, `/home/vietnh/apps/weai`) and destructive system commands (`rm -rf /`, `rm -rf ~`, `shutdown`, `reboot`, `poweroff`, `mkfs`, `dd if=`, `docker system prune`, `docker volume prune`, `iptables`, `ufw`, `tailscale down/logout`).
- Keeps normal app workflows completely unobstructed (`git`, `gh`, `docker compose up -d --build`, `docker compose logs`, syntax/build checks, HTTP health checks).

## Files

| File | Purpose |
| --- | --- |
| `server.py` | Streamable HTTP MCP server (`MCPServer`), pure-ASGI Bearer auth middleware, and 6 bounded tools. |
| `guardrails.py` | Constant-time Bearer verification, command denylist, protected-path checks, and output truncation. |
| `requirements.txt` | Pinned runtime dependencies matching WeAI (`mcp==2.3.0`, `uvicorn[standard]==0.54.0`, `httpx2==2.16.0`). |
| `node1-terminal-mcp.service` | `systemd` unit template for running as `vietnh` on Node 1. |
| `tests/test_node1_terminal_mcp.py` | Unit + real Streamable HTTP end-to-end pytest suite. |

## Tools exposed

1. `run_shell(command, cwd=None, timeout_seconds=120)` — runs bash command (`bash -lc`) with denylist + protected-cwd checks, process-group timeout cleanup, and bounded JSON output (`exit_code`, `stdout`, `stderr`, `timed_out`, `duration_ms`, `truncated`).
2. `read_file(path, start_line=1, end_line=300)` — reads UTF-8 text slices with line numbers (capped at 1000 lines per call, rejects binary files and protected paths).
3. `write_file(path, content)` — atomic UTF-8 file write (creates parent directories if needed, rejects protected paths).
4. `edit_file(path, target, replacement)` — atomic unique-match string replacement (fails clearly on 0 or >1 matches, rejects protected paths).
5. `list_directory(path='.', max_depth=2)` — bounded tree listing (max depth 5, max 500 entries, skips recursing into `.git`, `node_modules`, `__pycache__`, `.venv`, `venv`, `.next`, `dist`, `build`).
6. `check_http_health(url, timeout_seconds=10)` — HTTP/HTTPS GET health check returning `ok`, `status_code`, `final_url`, `elapsed_ms`, `content_type`, and a bounded excerpt (max 1000 chars).

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `NODE1_MCP_TOKEN` | *(required)* | Shared Bearer secret. Server refuses to start and HTTP middleware returns `503` if unset/empty. |
| `MCP_HOST` | `127.0.0.1` | Bind address. Set to Node 1 Tailscale IP **`100.97.250.41`** in production. **Do not bind to `0.0.0.0` or expose via Cloudflare Tunnel.** |
| `MCP_PORT` | `8790` | Listen port. |
| `MCP_PATH` | `/mcp` | Streamable HTTP endpoint path. |
| `MCP_DEFAULT_CWD` | `/home/vietnh/apps/thai-qlkh` | Default workspace directory for `run_shell` and relative file paths. |
| `MCP_MAX_OUTPUT_CHARS` | `16000` | Max characters retained per output field (`stdout`, `stderr`, `content`, `entries`). |
| `MCP_DEFAULT_TIMEOUT` | `120` | Default `run_shell` timeout in seconds. |
| `MCP_MAX_TIMEOUT` | `600` | Hard maximum `run_shell` timeout in seconds. |
| `MCP_ALLOWED_HOSTS` | *(empty)* | Optional comma-separated extra `Host` headers allowed by DNS rebinding protection (`*` disables check). Configured `MCP_HOST` and localhost are allowed automatically. |
| `MCP_STATELESS_HTTP` | `false` | Optional stateless Streamable HTTP mode. |
| `MCP_LOG_LEVEL` | `info` | Uvicorn log level. |

## Deploy on Node 1 (`weamis-node1-core` / `100.97.250.41`)

```bash
# 1. Copy this directory to Node 1
mkdir -p /home/vietnh/services/node1-terminal-mcp
# (copy server.py, guardrails.py, requirements.txt, node1-terminal-mcp.service here)

# 2. Create Python 3.11/3.12 virtualenv and install dependencies
cd /home/vietnh/services/node1-terminal-mcp
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

# 3. Generate a strong Bearer token and create the env file
TOKEN="$(openssl rand -hex 32)"
sudo tee /etc/node1-terminal-mcp.env >/dev/null <<EOF
NODE1_MCP_TOKEN=${TOKEN}
MCP_HOST=100.97.250.41
MCP_PORT=8790
MCP_DEFAULT_CWD=/home/vietnh/apps/thai-qlkh
EOF
sudo chown root:vietnh /etc/node1-terminal-mcp.env
sudo chmod 640 /etc/node1-terminal-mcp.env
echo "Save this token for WeAI Admin: ${TOKEN}"

# 4. Install and start systemd service
sudo cp node1-terminal-mcp.service /etc/systemd/system/node1-terminal-mcp.service
sudo systemctl daemon-reload
sudo systemctl enable --now node1-terminal-mcp.service
sudo systemctl status node1-terminal-mcp.service --no-pager
```

Note: Make sure user `vietnh` can run `docker compose` (is in the `docker` group) and has git/GitHub push access for `/home/vietnh/apps/thai-qlkh` (which currently hosts the static 5-file `QuanLyKhachHang` SPA — `index.html`, `app.js`, `style.css`, `universities.js`, `icon.jpg` — via the `thai-qlkh` Nginx container on `proxy-nw`).

## Verify Bearer Auth over Tailscale

From Node 2 (or any Tailscale peer):

```bash
# Expect HTTP 401 (no token)
curl -i -X POST http://100.97.250.41:8790/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize"}'

# Expect HTTP 401 (wrong token)
curl -i -X POST http://100.97.250.41:8790/mcp \
  -H 'Authorization: Bearer wrong-token' \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize"}'

# Check journal logs on Node 1
sudo journalctl -u node1-terminal-mcp.service -n 50 --no-pager
```

## WeAI Admin External Tools JSON Config & RBAC

In WeAI **Admin → Settings → External Tools**, add a connection matching `ToolServerConnection` (`packages/backend/weai/routers/configs.py`) in `TOOL_SERVER_CONNECTIONS`:

```json
{
  "url": "http://100.97.250.41:8790/mcp",
  "path": "",
  "type": "mcp",
  "auth_type": "bearer",
  "forward_cookies": false,
  "headers": null,
  "key": "<NODE1_MCP_TOKEN>",
  "info": {
    "id": "node1_terminal",
    "name": "Node 1 Terminal",
    "description": "Manage and deploy thai-qlkh on Node 1 over Tailscale"
  },
  "config": {
    "enable": true,
    "confirm_mutating_tools": false,
    "function_name_filter_list": "",
    "access_grants": [
      {
        "principal_type": "user",
        "principal_id": "<THAI_USER_ID>",
        "permission": "read"
      }
    ]
  }
}
```

### RBAC setup

- In `has_connection_access()` (`packages/backend/weai/utils/access_control/__init__.py`), an empty `access_grants` list makes the connection **admin-only**.
- Add `{ "principal_type": "user", "principal_id": "<THAI_USER_ID>", "permission": "read" }` (or a dedicated group grant) so **only** ông Thái (and admins if `BYPASS_ADMIN_ACCESS_CONTROL` is enabled) can connect and invoke `server:mcp:node1_terminal`. All other users are denied.
- Attach `server:mcp:node1_terminal` to ông Thái's model/workspace tool list (or select it in his chat).

> **Important backend note on `confirm_mutating_tools`:** Keep `"confirm_mutating_tools": false` in the connection `config` above. However, in the current codebase snapshot, `requires_mcp_tool_confirmation()` (`packages/backend/weai/utils/chat_runtime/tool_execution.py:136`) checks `tool.get('confirm_mutating_tools') is False`, while `_connect_mcp_tool_server()` (`packages/backend/weai/utils/chat_runtime/tool_resolution.py:341-352`) does **not yet copy** `config.confirm_mutating_tools` onto the resolved tool dict. Until that backend line is wired up, WeAI may still prompt for confirmation on `write_file` and `edit_file` (because `write` and `edit` are in `_MUTATING_MCP_TOKENS`).

## Guardrails summary

- **Blocked commands:** `traefik`, `cloudflared`, `weai-prod`/`weai-dev`, paths under `/home/vietnh/apps/{traefik,cloudflared-local,weai}` (also `~/apps/...` and `$HOME/apps/...`), `rm -rf /`, `rm -rf /*`, `rm -rf ~`, `rm -rf $HOME` (including combined/split flags and `sudo`), `shutdown`, `reboot`, `poweroff`, `mkfs`, `dd ... if=`, `docker system prune`, `docker volume prune`, `iptables`, `ufw`, `tailscale down`/`logout`.
- **Blocked file/cwd paths:** `/home/vietnh/apps/traefik`, `/home/vietnh/apps/cloudflared-local`, `/home/vietnh/apps/weai` (resolved against traversal `..`).
- **Allowed app commands:** `git`, `gh`, `docker compose up -d --build`, `docker compose logs`, `docker ps`, `npm run build`, `rm -rf node_modules`, `rm -rf ./dist`, syntax checks, `curl` health probes.

## Running the unit & Streamable HTTP tests

From the repository root (uses `uv` with Python 3.12 and `mcp==2.3.0`):

```powershell
uv run --no-project --python 3.12 --with "mcp==2.3.0" --with "uvicorn[standard]==0.54.0" --with "httpx2==2.16.0" --with pytest python -m pytest scripts/node1_terminal_mcp/tests
```

## Stop / remove

```bash
sudo systemctl disable --now node1-terminal-mcp.service
sudo rm -f /etc/systemd/system/node1-terminal-mcp.service /etc/node1-terminal-mcp.env
sudo systemctl daemon-reload
```
