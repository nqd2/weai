# WeAI & QuanLyKhachHang Uptime Monitor

Lightweight, stdlib-only Python cron/systemd monitor that probes HTTP endpoints and sends transition alerts to **Telegram** (`MarkdownV2`) and optionally **Discord** webhooks.

## Features

- **Zero external dependencies**: uses Python 3 stdlib (`urllib`, `json`, `zoneinfo`).
- **Portfolio Telegram formatting parity**:
  - Exact `MarkdownV2` escaping (`escape_telegram_markdown`)
  - `Asia/Ho_Chi_Minh` timestamps (`HH:MM:SS D/M/YYYY`)
  - HTTP `429` retry with random jitter inside a 5-second retry budget (max 2 retries)
- **Transition-based alerting** (persisted atomically in `STATE_FILE`):
  - Initial `UNKNOWN -> UP` is silent (no noisy startup spam)
  - `UP -> DOWN` only after `FAIL_THRESHOLD` consecutive failures (default: `2`)
  - `STILL_DOWN` reminder only after `REMINDER_COOLDOWN_SECONDS` (default: `1800` = 30 min)
  - `DOWN -> UP` recovery alert with total outage duration
  - Failed alert deliveries retry on the next timer run instead of being dropped
- **Optional Discord webhook** support (`DISCORD_WEBHOOK_URL`) with `allowed_mentions: {"parse": []}` and 429 retry handling.
- **Secret redaction**: bot tokens and webhook URLs are redacted from error messages.

## Files

| File | Purpose |
| --- | --- |
| `monitor.py` | Main monitor script (CLI + importable module) |
| `targets.example.json` | Example target definitions (WeAI prod + QuanLyKhachHang) |
| `.env.example` | Environment variable template (never commit real `.env`) |
| `weai-uptime-monitor.service` | systemd oneshot unit |
| `weai-uptime-monitor.timer` | systemd timer (every 2 minutes) |
| `test_monitor.py` | pytest unit test suite |

## Quick Start (Local Dry-Run)

```bash
python3 scripts/uptime_monitor/monitor.py \
  --config scripts/uptime_monitor/targets.example.json \
  --state /tmp/uptime-state.json \
  --dry-run \
  --verbose
```

## Install on Node 1 (`systemd`)

```bash
sudo install -d -m 755 /opt/weai-uptime-monitor
sudo install -m 755 scripts/uptime_monitor/monitor.py /opt/weai-uptime-monitor/monitor.py

sudo install -d -m 750 -o root -g vietnh /etc/weai-uptime-monitor
sudo cp scripts/uptime_monitor/targets.example.json /etc/weai-uptime-monitor/targets.json
sudo cp scripts/uptime_monitor/.env.example /etc/weai-uptime-monitor/monitor.env
sudo chown root:vietnh /etc/weai-uptime-monitor/monitor.env /etc/weai-uptime-monitor/targets.json
sudo chmod 640 /etc/weai-uptime-monitor/monitor.env /etc/weai-uptime-monitor/targets.json

# Edit /etc/weai-uptime-monitor/targets.json (set ông Thái's real subdomain)
# Edit /etc/weai-uptime-monitor/monitor.env (set TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, optional DISCORD_WEBHOOK_URL)

sudo cp scripts/uptime_monitor/weai-uptime-monitor.service /etc/systemd/system/
sudo cp scripts/uptime_monitor/weai-uptime-monitor.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now weai-uptime-monitor.timer
```

> Note: You can also run `scripts/thai_qlkh_deploy/setup-node1.sh --install-systemd` to automate this setup idempotently.

## Verify

```bash
# Send a synthetic test alert
sudo -u vietnh env ENV_FILE=/etc/weai-uptime-monitor/monitor.env \
  python3 /opt/weai-uptime-monitor/monitor.py --test-alert

# Check timer schedule and logs
systemctl list-timers weai-uptime-monitor.timer
sudo journalctl -u weai-uptime-monitor.service -n 50 --no-pager
```

## Run Tests

```bash
python3 -m pytest scripts/uptime_monitor/test_monitor.py
# or with uv:
uv run --with pytest pytest scripts/uptime_monitor/test_monitor.py
```
