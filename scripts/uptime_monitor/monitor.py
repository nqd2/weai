#!/usr/bin/env python3
"""Lightweight HTTP uptime monitor with Telegram (MarkdownV2) and Discord alerts.

Designed to run on a systemd timer or cron (for example every 2 minutes).
Alert formatting and Telegram 429 retry behavior follow the Portfolio visit handler:
- MarkdownV2 escaping with the full Telegram special-character set
- Asia/Ho_Chi_Minh timestamp formatting (`HH:MM:SS D/M/YYYY`)
- Rate-limit (429) retries with random jitter inside a bounded retry budget

Uses Python stdlib only. Never logs secrets such as bot tokens or webhook URLs.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - Python <3.9 fallback
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment,misc]

TELEGRAM_MAX_RATE_LIMIT_RETRIES = 2
TELEGRAM_RETRY_BUDGET_MS = 5000
DISCORD_MAX_RATE_LIMIT_RETRIES = 2
DISCORD_RETRY_BUDGET_MS = 5000
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_FAIL_THRESHOLD = 2
DEFAULT_REMINDER_COOLDOWN_SECONDS = 1800.0
DEFAULT_STATE_FILE = "/var/lib/weai-uptime-monitor/state.json"
DEFAULT_USER_AGENT = "weai-uptime-monitor/1.0"
STATE_VERSION = 1

# Exact special character set from Portfolio/src/app/api/visit/handler.mjs
TELEGRAM_MARKDOWN_SPECIAL = frozenset(
    {
        "_",
        "*",
        "[",
        "]",
        "(",
        ")",
        "~",
        "`",
        ">",
        "#",
        "+",
        "-",
        "=",
        "|",
        "{",
        "}",
        ".",
        "!",
        "\\",
    }
)

_VIETNAM_TZ_FALLBACK = dt.timezone(dt.timedelta(hours=7), name="ICT")


def _get_vietnam_tz() -> dt.tzinfo:
    if ZoneInfo is not None:
        try:
            return ZoneInfo("Asia/Ho_Chi_Minh")
        except ZoneInfoNotFoundError:
            pass
    return _VIETNAM_TZ_FALLBACK


def escape_telegram_markdown(value: Any) -> str:
    """Escape text for Telegram Bot API MarkdownV2 parse mode."""
    return "".join(
        f"\\{ch}" if ch in TELEGRAM_MARKDOWN_SPECIAL else ch for ch in str(value)
    )


def format_vietnam_time(when: dt.datetime | None = None) -> str:
    """Format a timestamp in Asia/Ho_Chi_Minh as `HH:MM:SS D/M/YYYY`."""
    tz = _get_vietnam_tz()
    if when is None:
        local = dt.datetime.now(tz)
    elif when.tzinfo is None:
        local = when.replace(tzinfo=dt.timezone.utc).astimezone(tz)
    else:
        local = when.astimezone(tz)
    return (
        f"{local.hour:02d}:{local.minute:02d}:{local.second:02d} "
        f"{local.day}/{local.month}/{local.year}"
    )


def format_duration(seconds: float) -> str:
    """Format an outage duration into a compact human-readable string."""
    total = max(0, int(round(seconds)))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def redact_secret(text: str, *secrets: str) -> str:
    """Strip configured secrets and Telegram bot token patterns from log text."""
    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, "[REDACTED]")
    result = re.sub(r"/bot[^/\s]+/", "/bot[REDACTED]/", result)
    result = re.sub(
        r"(https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d+/)[^\s/?#]+",
        r"\1[REDACTED]",
        result,
    )
    return result


def load_env_file(path: Path) -> dict[str, str]:
    """Parse a simple .env file into a dict without executing shell syntax."""
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        loaded[key] = value
    return loaded


def apply_env_file(path: Path) -> None:
    """Load values from .env into os.environ without overriding existing vars."""
    for key, value in load_env_file(path).items():
        os.environ.setdefault(key, value)


@dataclasses.dataclass(frozen=True)
class Target:
    name: str
    url: str
    method: str = "GET"
    expected_status: tuple[int, ...] = (200,)
    expected_json: dict[str, Any] = dataclasses.field(default_factory=dict)
    expected_substring: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    fail_threshold: int = DEFAULT_FAIL_THRESHOLD
    reminder_cooldown_seconds: float = DEFAULT_REMINDER_COOLDOWN_SECONDS
    enabled: bool = True

    def validate(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("Target name must be non-empty")
        parsed = urllib.parse.urlparse(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Target {self.name!r} has invalid URL scheme/host: {self.url!r}")
        if not self.expected_status:
            raise ValueError(f"Target {self.name!r} must define at least one expected_status")
        if self.timeout_seconds <= 0:
            raise ValueError(f"Target {self.name!r} timeout_seconds must be > 0")
        if self.fail_threshold < 1:
            raise ValueError(f"Target {self.name!r} fail_threshold must be >= 1")
        if self.reminder_cooldown_seconds < 0:
            raise ValueError(f"Target {self.name!r} reminder_cooldown_seconds must be >= 0")


@dataclasses.dataclass(frozen=True)
class ProbeResult:
    ok: bool
    status_code: int | None
    latency_ms: float
    error: str | None = None
    body_excerpt: str = ""


@dataclasses.dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    headers: dict[str, str]


@dataclasses.dataclass(frozen=True)
class AlertEvent:
    kind: str  # "DOWN" | "STILL_DOWN" | "RECOVERED" | "TEST"
    target: Target
    probe: ProbeResult
    consecutive_failures: int
    checked_at: dt.datetime
    downtime_seconds: float | None = None


HttpRequestFn = Callable[[str, str, bytes | None, dict[str, str], float], HttpResponse]


def default_http_request(
    url: str,
    method: str,
    data: bytes | None,
    headers: dict[str, str],
    timeout: float,
) -> HttpResponse:
    """Execute an HTTP request using stdlib urllib, returning HTTP errors as responses."""
    req = urllib.request.Request(url=url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(status=int(resp.status), body=resp.read(), headers=resp_headers)
    except urllib.error.HTTPError as exc:
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            body = exc.read()
        except Exception:
            body = b""
        return HttpResponse(status=int(exc.code), body=body, headers=resp_headers)


def _parse_expected_status(raw: Any) -> tuple[int, ...]:
    if raw is None:
        return (200,)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return (raw,)
    if isinstance(raw, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in raw):
        return tuple(raw)
    raise ValueError(f"Invalid expected_status value: {raw!r}")


def _target_from_dict(
    item: dict[str, Any],
    default_fail_threshold: int,
    default_cooldown: float,
    default_timeout: float,
) -> Target:
    if not isinstance(item, dict):
        raise ValueError("Each target entry must be a JSON object")
    expected_json = item.get("expected_json") or {}
    if not isinstance(expected_json, dict):
        raise ValueError(f"Target {item.get('name')!r} expected_json must be an object")
    target = Target(
        name=str(item.get("name", "")).strip(),
        url=str(item.get("url", "")).strip(),
        method=str(item.get("method", "GET")).upper(),
        expected_status=_parse_expected_status(item.get("expected_status")),
        expected_json=expected_json,
        expected_substring=(
            str(item["expected_substring"])
            if item.get("expected_substring") is not None
            else None
        ),
        timeout_seconds=float(item.get("timeout_seconds", default_timeout)),
        fail_threshold=int(item.get("fail_threshold", default_fail_threshold)),
        reminder_cooldown_seconds=float(
            item.get("reminder_cooldown_seconds", default_cooldown)
        ),
        enabled=bool(item.get("enabled", True)),
    )
    target.validate()
    return target


def default_targets(
    fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
    cooldown_seconds: float = DEFAULT_REMINDER_COOLDOWN_SECONDS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[Target]:
    """Return default WeAI + QuanLyKhachHang targets when no config file is supplied."""
    weai_url = os.environ.get("WEAI_HEALTH_URL", "https://weai.ducnq.io.vn/health").strip()
    thai_url = os.environ.get("THAI_SITE_URL", "").strip()
    targets = [
        Target(
            name="WeAI Production",
            url=weai_url,
            expected_status=(200,),
            expected_json={"status": True},
            timeout_seconds=timeout_seconds,
            fail_threshold=fail_threshold,
            reminder_cooldown_seconds=cooldown_seconds,
        )
    ]
    if thai_url:
        targets.append(
            Target(
                name="QuanLyKhachHang (Thai)",
                url=thai_url,
                expected_status=(200,),
                timeout_seconds=timeout_seconds,
                fail_threshold=fail_threshold,
                reminder_cooldown_seconds=cooldown_seconds,
            )
        )
    for target in targets:
        target.validate()
    return targets


def load_targets(
    config_path: Path | None = None,
    *,
    fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
    cooldown_seconds: float = DEFAULT_REMINDER_COOLDOWN_SECONDS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[Target]:
    """Load probe targets from TARGETS_JSON env var, JSON file, or defaults."""
    raw_inline = os.environ.get("TARGETS_JSON", "").strip()
    payload: Any = None
    if raw_inline:
        payload = json.loads(raw_inline)
    elif config_path is not None:
        if not config_path.is_file():
            raise FileNotFoundError(f"Targets config file not found: {config_path}")
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    else:
        return default_targets(
            fail_threshold=fail_threshold,
            cooldown_seconds=cooldown_seconds,
            timeout_seconds=timeout_seconds,
        )

    if isinstance(payload, dict):
        items = payload.get("targets")
        if not isinstance(items, list):
            raise ValueError("Targets config object must contain a 'targets' list")
    elif isinstance(payload, list):
        items = payload
    else:
        raise ValueError("Targets config must be a JSON array or {'targets': [...]}")

    targets = [
        _target_from_dict(item, fail_threshold, cooldown_seconds, timeout_seconds)
        for item in items
    ]
    return [t for t in targets if t.enabled]


def probe_target(
    target: Target,
    *,
    http_request: HttpRequestFn = default_http_request,
    monotonic: Callable[[], float] = time.monotonic,
) -> ProbeResult:
    """Probe a single HTTP target and validate status, JSON fields, and substring."""
    started = monotonic()
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json, text/html, */*"}
    try:
        resp = http_request(target.url, target.method, None, headers, target.timeout_seconds)
    except Exception as exc:
        elapsed_ms = max(0.0, (monotonic() - started) * 1000.0)
        return ProbeResult(
            ok=False,
            status_code=None,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {exc}",
        )

    elapsed_ms = max(0.0, (monotonic() - started) * 1000.0)
    body_text = resp.body.decode("utf-8", errors="replace")
    excerpt = body_text.strip().replace("\n", " ")[:200]

    if resp.status not in target.expected_status:
        expected = "/".join(str(s) for s in target.expected_status)
        return ProbeResult(
            ok=False,
            status_code=resp.status,
            latency_ms=elapsed_ms,
            error=f"Expected HTTP {expected}, got {resp.status}",
            body_excerpt=excerpt,
        )

    if target.expected_json:
        try:
            parsed = json.loads(body_text)
        except json.JSONDecodeError:
            return ProbeResult(
                ok=False,
                status_code=resp.status,
                latency_ms=elapsed_ms,
                error="Response body is not valid JSON",
                body_excerpt=excerpt,
            )
        if not isinstance(parsed, dict):
            return ProbeResult(
                ok=False,
                status_code=resp.status,
                latency_ms=elapsed_ms,
                error="Expected JSON object response",
                body_excerpt=excerpt,
            )
        for key, expected_val in target.expected_json.items():
            if key not in parsed:
                return ProbeResult(
                    ok=False,
                    status_code=resp.status,
                    latency_ms=elapsed_ms,
                    error=f"Missing JSON key {key!r}",
                    body_excerpt=excerpt,
                )
            actual_val = parsed[key]
            # Strict bool/int equality (avoid True == 1)
            if type(actual_val) is not type(expected_val) or actual_val != expected_val:
                return ProbeResult(
                    ok=False,
                    status_code=resp.status,
                    latency_ms=elapsed_ms,
                    error=f"JSON {key!r} expected {expected_val!r}, got {actual_val!r}",
                    body_excerpt=excerpt,
                )

    if target.expected_substring is not None and target.expected_substring not in body_text:
        return ProbeResult(
            ok=False,
            status_code=resp.status,
            latency_ms=elapsed_ms,
            error=f"Expected text {target.expected_substring!r} not found in body",
            body_excerpt=excerpt,
        )

    return ProbeResult(
        ok=True,
        status_code=resp.status,
        latency_ms=elapsed_ms,
        error=None,
        body_excerpt=excerpt,
    )


def load_state(state_path: Path) -> dict[str, Any]:
    """Load persisted monitor state; gracefully reset if missing or corrupt."""
    if not state_path.is_file():
        return {"version": STATE_VERSION, "targets": {}}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("targets"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": STATE_VERSION, "targets": {}}


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    """Atomically write monitor state JSON using a temp file and os.replace."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".state-", suffix=".tmp", dir=str(state_path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, state_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _empty_entry() -> dict[str, Any]:
    return {
        "status": "UNKNOWN",
        "consecutive_failures": 0,
        "consecutive_successes": 0,
        "last_checked_at": None,
        "last_status_change_at": None,
        "last_alert_at": None,
        "down_since": None,
        "last_error": None,
        "last_http_status": None,
        "last_latency_ms": None,
    }


def evaluate_transition(
    entry: dict[str, Any] | None,
    target: Target,
    probe: ProbeResult,
    now_ts: float,
    checked_at: dt.datetime,
) -> tuple[dict[str, Any], AlertEvent | None]:
    """Compute the next state entry and optional alert event for a target probe.

    Alert policy:
    - Initial UNKNOWN -> UP: silent (avoid noisy startup alerts).
    - Consecutive failures < fail_threshold: stay UP/UNKNOWN, no alert.
    - Consecutive failures >= fail_threshold while not DOWN: emit DOWN alert.
    - While DOWN and still failing: emit STILL_DOWN reminder only after cooldown.
    - While DOWN and probe succeeds: emit RECOVERED alert with outage duration.
    """
    prev = _empty_entry()
    if isinstance(entry, dict):
        prev.update(entry)

    prev_status = str(prev.get("status") or "UNKNOWN")
    prev_failures = int(prev.get("consecutive_failures") or 0)
    prev_successes = int(prev.get("consecutive_successes") or 0)
    prev_down_since = prev.get("down_since")
    prev_last_alert = prev.get("last_alert_at")

    next_entry = dict(prev)
    next_entry["last_checked_at"] = now_ts
    next_entry["last_http_status"] = probe.status_code
    next_entry["last_latency_ms"] = round(probe.latency_ms, 1)
    next_entry["last_error"] = probe.error

    event: AlertEvent | None = None

    if probe.ok:
        next_entry["consecutive_failures"] = 0
        next_entry["consecutive_successes"] = prev_successes + 1
        if prev_status == "DOWN":
            downtime = (
                max(0.0, now_ts - float(prev_down_since))
                if prev_down_since is not None
                else None
            )
            event = AlertEvent(
                kind="RECOVERED",
                target=target,
                probe=probe,
                consecutive_failures=prev_failures,
                checked_at=checked_at,
                downtime_seconds=downtime,
            )
            next_entry["status"] = "UP"
            next_entry["down_since"] = None
            next_entry["last_status_change_at"] = now_ts
        else:
            next_entry["status"] = "UP"
            if prev_status != "UP":
                next_entry["last_status_change_at"] = now_ts
    else:
        failures = prev_failures + 1
        next_entry["consecutive_failures"] = failures
        next_entry["consecutive_successes"] = 0

        if prev_status == "DOWN":
            should_remind = prev_last_alert is None or (
                now_ts - float(prev_last_alert) >= target.reminder_cooldown_seconds
            )
            if should_remind:
                downtime = (
                    max(0.0, now_ts - float(prev_down_since))
                    if prev_down_since is not None
                    else None
                )
                event = AlertEvent(
                    kind="STILL_DOWN",
                    target=target,
                    probe=probe,
                    consecutive_failures=failures,
                    checked_at=checked_at,
                    downtime_seconds=downtime,
                )
        elif failures >= target.fail_threshold:
            next_entry["status"] = "DOWN"
            next_entry["down_since"] = now_ts
            next_entry["last_status_change_at"] = now_ts
            next_entry["last_alert_at"] = None
            event = AlertEvent(
                kind="DOWN",
                target=target,
                probe=probe,
                consecutive_failures=failures,
                checked_at=checked_at,
                downtime_seconds=0.0,
            )
        else:
            next_entry["status"] = prev_status

    return next_entry, event


def apply_delivery_outcome(
    entry: dict[str, Any],
    event: AlertEvent | None,
    delivered: bool,
    now_ts: float,
    *,
    prev_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Update state after attempting alert delivery so failed alerts retry next tick."""
    if event is None:
        return entry
    updated = dict(entry)
    if delivered:
        updated["last_alert_at"] = now_ts
        return updated

    if event.kind == "DOWN":
        # Stay DOWN, keep last_alert_at=None so next run retries alert immediately.
        updated["last_alert_at"] = None
    elif event.kind == "STILL_DOWN":
        # Keep previous last_alert_at unchanged so reminder retries next run.
        updated["last_alert_at"] = prev_entry.get("last_alert_at") if prev_entry else None
    elif event.kind == "RECOVERED":
        # Keep status DOWN and original down_since so recovery alert retries next run.
        updated["status"] = "DOWN"
        if prev_entry is not None:
            updated["down_since"] = prev_entry.get("down_since")
            updated["last_status_change_at"] = prev_entry.get("last_status_change_at")
            updated["last_alert_at"] = prev_entry.get("last_alert_at")
    return updated


def format_telegram_message(event: AlertEvent) -> str:
    """Format an uptime alert event using Portfolio's Telegram MarkdownV2 style."""
    headers = {
        "DOWN": "🔴 *SERVICE DOWN*",
        "STILL_DOWN": "🟠 *SERVICE STILL DOWN*",
        "RECOVERED": "🟢 *SERVICE RECOVERED*",
        "TEST": "🧪 *UPTIME MONITOR TEST*",
    }
    lines = [
        headers.get(event.kind, "ℹ️ *UPTIME ALERT*"),
        "",
        "🕒 *Time:* " + escape_telegram_markdown(format_vietnam_time(event.checked_at)),
        "🎯 *Target:* " + escape_telegram_markdown(event.target.name),
        "🔗 *URL:* " + escape_telegram_markdown(event.target.url),
    ]
    if event.probe.status_code is not None:
        lines.append("📡 *HTTP:* " + escape_telegram_markdown(event.probe.status_code))
    lines.append(
        "⏱️ *Latency:* " + escape_telegram_markdown(f"{event.probe.latency_ms:.0f} ms")
    )
    if event.probe.error:
        lines.append("⚠️ *Error:* " + escape_telegram_markdown(event.probe.error[:300]))
    if event.kind in ("DOWN", "STILL_DOWN"):
        lines.append(
            "📉 *Consecutive failures:* "
            + escape_telegram_markdown(event.consecutive_failures)
        )
    if event.downtime_seconds is not None and event.kind in ("STILL_DOWN", "RECOVERED"):
        lines.append(
            "⏳ *Downtime:* "
            + escape_telegram_markdown(format_duration(event.downtime_seconds))
        )
    return "\n".join(lines)


def format_discord_message(event: AlertEvent) -> str:
    """Format an uptime alert event as plain Discord Markdown."""
    headers = {
        "DOWN": "🔴 **SERVICE DOWN**",
        "STILL_DOWN": "🟠 **SERVICE STILL DOWN**",
        "RECOVERED": "🟢 **SERVICE RECOVERED**",
        "TEST": "🧪 **UPTIME MONITOR TEST**",
    }
    lines = [
        headers.get(event.kind, "ℹ️ **UPTIME ALERT**"),
        f"🕒 **Time:** {format_vietnam_time(event.checked_at)}",
        f"🎯 **Target:** {event.target.name}",
        f"🔗 **URL:** <{event.target.url}>",
    ]
    if event.probe.status_code is not None:
        lines.append(f"📡 **HTTP:** {event.probe.status_code}")
    lines.append(f"⏱️ **Latency:** {event.probe.latency_ms:.0f} ms")
    if event.probe.error:
        lines.append(f"⚠️ **Error:** `{event.probe.error[:300]}`")
    if event.kind in ("DOWN", "STILL_DOWN"):
        lines.append(f"📉 **Consecutive failures:** {event.consecutive_failures}")
    if event.downtime_seconds is not None and event.kind in ("STILL_DOWN", "RECOVERED"):
        lines.append(f"⏳ **Downtime:** {format_duration(event.downtime_seconds)}")
    return "\n".join(lines)


def _parse_retry_after(
    result: dict[str, Any] | None, headers: dict[str, str]
) -> float | None:
    if isinstance(result, dict):
        params = result.get("parameters")
        if isinstance(params, dict) and params.get("retry_after") is not None:
            try:
                value = float(params["retry_after"])
                if value >= 0:
                    return value
            except (TypeError, ValueError):
                pass
        if result.get("retry_after") is not None:
            try:
                value = float(result["retry_after"])
                if value >= 0:
                    return value
            except (TypeError, ValueError):
                pass
    header_val = headers.get("retry-after")
    if header_val is not None:
        try:
            value = float(header_val)
            if value >= 0:
                return value
        except ValueError:
            pass
    return None


def send_telegram_alert(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    http_request: HttpRequestFn = default_http_request,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_ms_fn: Callable[[], int] | None = None,
    timeout_seconds: float = 10.0,
) -> tuple[bool, str | None]:
    """Send a MarkdownV2 message to Telegram with 429 retry + jitter budget."""
    if not bot_token or not chat_id:
        return False, "Missing Telegram credentials"

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "MarkdownV2",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": DEFAULT_USER_AGENT}
    jitter_source = jitter_ms_fn or (lambda: random.randrange(250))

    retry_budget_ms = TELEGRAM_RETRY_BUDGET_MS
    for attempt in range(TELEGRAM_MAX_RATE_LIMIT_RETRIES + 1):
        try:
            resp = http_request(url, "POST", payload, headers, timeout_seconds)
        except Exception as exc:
            return False, redact_secret(f"Telegram request error: {exc}", bot_token)

        result: dict[str, Any] | None = None
        if resp.body:
            try:
                parsed = json.loads(resp.body.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    result = parsed
            except json.JSONDecodeError:
                result = None

        if 200 <= resp.status < 300 and isinstance(result, dict) and result.get("ok") is True:
            return True, None

        is_rate_limited = resp.status == 429 or (
            isinstance(result, dict) and result.get("error_code") == 429
        )
        retry_after = _parse_retry_after(result, resp.headers)
        if (
            not is_rate_limited
            or attempt == TELEGRAM_MAX_RATE_LIMIT_RETRIES
            or retry_after is None
        ):
            desc = (
                str(result.get("description", ""))
                if isinstance(result, dict)
                else ""
            )
            detail = f"HTTP {resp.status}" + (f": {desc}" if desc else "")
            return False, redact_secret(f"Telegram notification failed ({detail})", bot_token)

        delay_ms = max(1000, int(retry_after * 1000)) + int(jitter_source())
        if delay_ms > retry_budget_ms:
            return False, f"Telegram 429 retry exceeded {TELEGRAM_RETRY_BUDGET_MS}ms budget"
        retry_budget_ms -= delay_ms
        sleep_fn(delay_ms / 1000.0)

    return False, "Telegram notification exhausted retries"


def send_discord_alert(
    webhook_url: str,
    content: str,
    *,
    http_request: HttpRequestFn = default_http_request,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_ms_fn: Callable[[], int] | None = None,
    timeout_seconds: float = 10.0,
) -> tuple[bool, str | None]:
    """Send a message to a Discord webhook with 429 retry + jitter budget."""
    if not webhook_url:
        return False, "Missing Discord webhook URL"

    payload = json.dumps(
        {"content": content, "allowed_mentions": {"parse": []}}
    ).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": DEFAULT_USER_AGENT}
    jitter_source = jitter_ms_fn or (lambda: random.randrange(250))

    retry_budget_ms = DISCORD_RETRY_BUDGET_MS
    for attempt in range(DISCORD_MAX_RATE_LIMIT_RETRIES + 1):
        try:
            resp = http_request(webhook_url, "POST", payload, headers, timeout_seconds)
        except Exception as exc:
            return False, redact_secret(f"Discord request error: {exc}", webhook_url)

        if resp.status in (200, 204):
            return True, None

        result: dict[str, Any] | None = None
        if resp.body:
            try:
                parsed = json.loads(resp.body.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    result = parsed
            except json.JSONDecodeError:
                result = None

        retry_after = _parse_retry_after(result, resp.headers)
        if (
            resp.status != 429
            or attempt == DISCORD_MAX_RATE_LIMIT_RETRIES
            or retry_after is None
        ):
            return False, redact_secret(
                f"Discord notification failed (HTTP {resp.status})", webhook_url
            )

        delay_ms = max(1000, int(retry_after * 1000)) + int(jitter_source())
        if delay_ms > retry_budget_ms:
            return False, f"Discord 429 retry exceeded {DISCORD_RETRY_BUDGET_MS}ms budget"
        retry_budget_ms -= delay_ms
        sleep_fn(delay_ms / 1000.0)

    return False, "Discord notification exhausted retries"


def dispatch_alert(
    event: AlertEvent,
    *,
    telegram_bot_token: str = "",
    telegram_chat_id: str = "",
    discord_webhook_url: str = "",
    http_request: HttpRequestFn = default_http_request,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_ms_fn: Callable[[], int] | None = None,
    dry_run: bool = False,
) -> tuple[bool, list[str]]:
    """Send an alert event to all configured channels.

    Returns (delivered, errors). If no channels are configured or dry_run is True,
    returns (True, []) so state transitions proceed cleanly without spurious retries.
    """
    has_telegram = bool(telegram_bot_token and telegram_chat_id)
    has_discord = bool(discord_webhook_url)

    if dry_run:
        return True, []
    if not has_telegram and not has_discord:
        return True, []

    any_ok = False
    errors: list[str] = []

    if has_telegram:
        tg_text = format_telegram_message(event)
        ok, err = send_telegram_alert(
            telegram_bot_token,
            telegram_chat_id,
            tg_text,
            http_request=http_request,
            sleep_fn=sleep_fn,
            jitter_ms_fn=jitter_ms_fn,
        )
        if ok:
            any_ok = True
        elif err:
            errors.append(err)

    if has_discord:
        dc_text = format_discord_message(event)
        ok, err = send_discord_alert(
            discord_webhook_url,
            dc_text,
            http_request=http_request,
            sleep_fn=sleep_fn,
            jitter_ms_fn=jitter_ms_fn,
        )
        if ok:
            any_ok = True
        elif err:
            errors.append(err)

    return any_ok, errors


def run_once(
    targets: list[Target],
    state_path: Path,
    *,
    telegram_bot_token: str = "",
    telegram_chat_id: str = "",
    discord_webhook_url: str = "",
    http_request: HttpRequestFn = default_http_request,
    now_fn: Callable[[], float] = time.time,
    monotonic_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_ms_fn: Callable[[], int] | None = None,
    dry_run: bool = False,
    verbose: bool = False,
) -> list[AlertEvent]:
    """Run one complete probe + state transition + alert cycle."""
    state = load_state(state_path)
    target_states = state.setdefault("targets", {})
    emitted: list[AlertEvent] = []

    for target in targets:
        now_ts = now_fn()
        checked_at = dt.datetime.fromtimestamp(now_ts, tz=dt.timezone.utc)
        probe = probe_target(target, http_request=http_request, monotonic=monotonic_fn)
        prev_entry = target_states.get(target.name)
        next_entry, event = evaluate_transition(
            prev_entry, target, probe, now_ts, checked_at
        )

        if verbose:
            status_label = "OK" if probe.ok else f"FAIL ({probe.error})"
            print(
                f"[{format_vietnam_time(checked_at)}] {target.name}: {status_label} "
                f"status={probe.status_code} latency={probe.latency_ms:.0f}ms "
                f"state={next_entry['status']}"
                + (f" alert={event.kind}" if event else ""),
                file=sys.stderr,
            )

        if event is not None:
            if dry_run:
                print(
                    f"[DRY-RUN] Would send {event.kind} alert for {target.name}:\n"
                    f"{format_telegram_message(event)}",
                    file=sys.stderr,
                )
            delivered, errors = dispatch_alert(
                event,
                telegram_bot_token=telegram_bot_token,
                telegram_chat_id=telegram_chat_id,
                discord_webhook_url=discord_webhook_url,
                http_request=http_request,
                sleep_fn=sleep_fn,
                jitter_ms_fn=jitter_ms_fn,
                dry_run=dry_run,
            )
            for err in errors:
                print(f"[WARN] {err}", file=sys.stderr)
            next_entry = apply_delivery_outcome(
                next_entry, event, delivered, now_ts, prev_entry=prev_entry
            )
            emitted.append(event)

        target_states[target.name] = next_entry

    state["version"] = STATE_VERSION
    save_state(state_path, state)
    return emitted


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Probe HTTP endpoints and send transition alerts to Telegram/Discord."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to targets JSON config file (overrides TARGETS_FILE).",
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=None,
        help="Path to state JSON file (overrides STATE_FILE).",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional .env file to load before reading environment variables.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Probe and update state, print alerts instead of sending them.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print per-target probe results to stderr.",
    )
    parser.add_argument(
        "--test-alert",
        action="store_true",
        help="Send a single synthetic test alert to configured channels and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    script_dir = Path(__file__).resolve().parent
    env_file = args.env_file or Path(os.environ.get("ENV_FILE", str(script_dir / ".env")))
    apply_env_file(env_file)

    telegram_bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    discord_webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    if args.test_alert:
        test_event = AlertEvent(
            kind="TEST",
            target=Target(name="Uptime Monitor Self-Test", url="https://weai.ducnq.io.vn/health"),
            probe=ProbeResult(ok=True, status_code=200, latency_ms=12.0),
            consecutive_failures=0,
            checked_at=dt.datetime.now(dt.timezone.utc),
        )
        if not (telegram_bot_token and telegram_chat_id) and not discord_webhook_url:
            print(
                "[ERROR] No notification channel configured "
                "(set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID and/or DISCORD_WEBHOOK_URL).",
                file=sys.stderr,
            )
            return 2
        ok, errors = dispatch_alert(
            test_event,
            telegram_bot_token=telegram_bot_token,
            telegram_chat_id=telegram_chat_id,
            discord_webhook_url=discord_webhook_url,
            dry_run=args.dry_run,
        )
        for err in errors:
            print(f"[WARN] {err}", file=sys.stderr)
        return 0 if ok and not errors else 1

    fail_threshold = int(os.environ.get("FAIL_THRESHOLD", str(DEFAULT_FAIL_THRESHOLD)))
    cooldown_seconds = float(
        os.environ.get("REMINDER_COOLDOWN_SECONDS", str(int(DEFAULT_REMINDER_COOLDOWN_SECONDS)))
    )
    timeout_seconds = float(os.environ.get("HTTP_TIMEOUT_SECONDS", str(int(DEFAULT_TIMEOUT_SECONDS))))

    config_path = args.config
    if config_path is None:
        env_targets_file = os.environ.get("TARGETS_FILE", "").strip()
        if env_targets_file:
            config_path = Path(env_targets_file)

    state_path = args.state or Path(os.environ.get("STATE_FILE", DEFAULT_STATE_FILE))

    try:
        targets = load_targets(
            config_path,
            fail_threshold=fail_threshold,
            cooldown_seconds=cooldown_seconds,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        print(f"[ERROR] Failed to load targets config: {exc}", file=sys.stderr)
        return 2

    if not targets:
        print("[WARN] No enabled targets configured; nothing to check.", file=sys.stderr)
        return 0

    run_once(
        targets,
        state_path,
        telegram_bot_token=telegram_bot_token,
        telegram_chat_id=telegram_chat_id,
        discord_webhook_url=discord_webhook_url,
        dry_run=args.dry_run,
        verbose=args.verbose,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
