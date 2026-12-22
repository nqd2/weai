"""Unit tests for scripts/uptime_monitor/monitor.py."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

import monitor


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start
        self.mono = 100.0

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.mono += seconds


def _resp(status: int, body: Any = "", headers: dict[str, str] | None = None) -> monitor.HttpResponse:
    if isinstance(body, (dict, list)):
        raw = json.dumps(body).encode("utf-8")
    elif isinstance(body, bytes):
        raw = body
    else:
        raw = str(body).encode("utf-8")
    return monitor.HttpResponse(status=status, body=raw, headers=headers or {})


def test_escape_telegram_markdown_escapes_all_special_chars() -> None:
    specials = "_*[]()~`>#+-=|{}.!\\"
    escaped = monitor.escape_telegram_markdown(specials)
    assert escaped == "".join(f"\\{ch}" for ch in specials)
    assert monitor.escape_telegram_markdown("WeAI v1.0 (ok)!") == "WeAI v1\\.0 \\(ok\\)\\!"


def test_format_vietnam_time_uses_asia_ho_chi_minh() -> None:
    # 2026-01-05 18:04:09 UTC == 2026-01-06 01:04:09 UTC+7
    utc_dt = dt.datetime(2026, 1, 5, 18, 4, 9, tzinfo=dt.timezone.utc)
    assert monitor.format_vietnam_time(utc_dt) == "01:04:09 6/1/2026"


def test_format_duration_compact() -> None:
    assert monitor.format_duration(0) == "0s"
    assert monitor.format_duration(65) == "1m 5s"
    assert monitor.format_duration(3725) == "1h 2m 5s"
    assert monitor.format_duration(90061) == "1d 1h 1m 1s"


def test_redact_secret_masks_tokens_and_webhooks() -> None:
    raw = (
        "Failed POST https://api.telegram.org/bot123456:SECRET/sendMessage "
        "and https://discord.com/api/webhooks/999/abcdEFGH"
    )
    cleaned = monitor.redact_secret(raw, "123456:SECRET")
    assert "123456:SECRET" not in cleaned
    assert "abcdEFGH" not in cleaned
    assert "/bot[REDACTED]/" in cleaned
    assert "/api/webhooks/999/[REDACTED]" in cleaned


def test_probe_target_validates_status_and_json_boolean() -> None:
    target = monitor.Target(
        name="WeAI",
        url="https://weai.ducnq.io.vn/health",
        expected_status=(200,),
        expected_json={"status": True},
    )

    ok_res = monitor.probe_target(target, http_request=lambda *a: _resp(200, {"status": True}))
    assert ok_res.ok is True
    assert ok_res.status_code == 200

    # Integer 1 must NOT pass strict boolean True check.
    bad_type = monitor.probe_target(target, http_request=lambda *a: _resp(200, {"status": 1}))
    assert bad_type.ok is False
    assert "expected True" in (bad_type.error or "")

    bad_status = monitor.probe_target(target, http_request=lambda *a: _resp(502, "bad gateway"))
    assert bad_status.ok is False
    assert "Expected HTTP 200, got 502" in (bad_status.error or "")

    bad_json = monitor.probe_target(target, http_request=lambda *a: _resp(200, "not json"))
    assert bad_json.ok is False
    assert "valid JSON" in (bad_json.error or "")

    def boom(*_args: Any) -> monitor.HttpResponse:
        raise TimeoutError("timed out")

    exc_res = monitor.probe_target(target, http_request=boom)
    assert exc_res.ok is False
    assert exc_res.status_code is None
    assert "TimeoutError" in (exc_res.error or "")


def test_probe_target_validates_substring() -> None:
    target = monitor.Target(
        name="Thai",
        url="https://thai.ducnq.io.vn/",
        expected_substring="Quản lý khách hàng",
    )
    ok_res = monitor.probe_target(
        target, http_request=lambda *a: _resp(200, "<title>Quản lý khách hàng</title>")
    )
    assert ok_res.ok is True
    fail_res = monitor.probe_target(target, http_request=lambda *a: _resp(200, "<title>Other</title>"))
    assert fail_res.ok is False
    assert "not found" in (fail_res.error or "")


def test_transition_logic_threshold_cooldown_and_recovery(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    clock = _FakeClock()
    target = monitor.Target(
        name="WeAI Production",
        url="https://weai.ducnq.io.vn/health",
        expected_json={"status": True},
        fail_threshold=2,
        reminder_cooldown_seconds=1800,
    )

    sent_telegram: list[str] = []
    sent_discord: list[str] = []
    current_probe = _resp(200, {"status": True})

    def fake_http(url: str, method: str, data: bytes | None, headers: dict[str, str], timeout: float) -> monitor.HttpResponse:
        if "api.telegram.org" in url:
            assert data is not None
            payload = json.loads(data.decode("utf-8"))
            assert payload["parse_mode"] == "MarkdownV2"
            sent_telegram.append(payload["text"])
            return _resp(200, {"ok": True})
        if "discord.com/api/webhooks" in url:
            assert data is not None
            payload = json.loads(data.decode("utf-8"))
            assert payload["allowed_mentions"] == {"parse": []}
            sent_discord.append(payload["content"])
            return _resp(204, b"")
        return current_probe

    kwargs = dict(
        telegram_bot_token="123:tok",
        telegram_chat_id="-100999",
        discord_webhook_url="https://discord.com/api/webhooks/1/secret",
        http_request=fake_http,
        now_fn=clock.time,
        monotonic_fn=clock.monotonic,
    )

    # 1. Initial UP is silent.
    events = monitor.run_once([target], state_file, **kwargs)
    assert events == []
    assert sent_telegram == []
    assert sent_discord == []
    assert monitor.load_state(state_file)["targets"][target.name]["status"] == "UP"

    # 2. First failure stays UP (below threshold=2).
    clock.advance(120)
    current_probe = _resp(502, "bad gateway")
    events = monitor.run_once([target], state_file, **kwargs)
    assert events == []
    assert sent_telegram == []
    assert monitor.load_state(state_file)["targets"][target.name]["consecutive_failures"] == 1

    # 3. Second consecutive failure triggers UP -> DOWN alert.
    clock.advance(120)
    events = monitor.run_once([target], state_file, **kwargs)
    assert [e.kind for e in events] == ["DOWN"]
    assert len(sent_telegram) == 1
    assert len(sent_discord) == 1
    assert "SERVICE DOWN" in sent_telegram[0]
    assert "https://weai\\.ducnq\\.io\\.vn/health" in sent_telegram[0]
    assert "SERVICE DOWN" in sent_discord[0]

    # 4. Failure 10 min later is within 30 min cooldown -> silent.
    clock.advance(600)
    events = monitor.run_once([target], state_file, **kwargs)
    assert events == []
    assert len(sent_telegram) == 1

    # 5. Failure 20 min later (total 30 min since alert) -> STILL_DOWN reminder.
    clock.advance(1200)
    events = monitor.run_once([target], state_file, **kwargs)
    assert [e.kind for e in events] == ["STILL_DOWN"]
    assert len(sent_telegram) == 2
    assert "STILL DOWN" in sent_telegram[1]
    assert "30m" in sent_telegram[1]

    # 6. Probe recovers -> DOWN -> UP alert with total downtime (32m).
    clock.advance(120)
    current_probe = _resp(200, {"status": True})
    events = monitor.run_once([target], state_file, **kwargs)
    assert [e.kind for e in events] == ["RECOVERED"]
    assert len(sent_telegram) == 3
    assert "SERVICE RECOVERED" in sent_telegram[2]
    assert "32m" in sent_telegram[2]
    assert monitor.load_state(state_file)["targets"][target.name]["status"] == "UP"


def test_failed_delivery_retries_on_next_run(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    clock = _FakeClock()
    target = monitor.Target(
        name="WeAI",
        url="https://weai.ducnq.io.vn/health",
        fail_threshold=1,
        reminder_cooldown_seconds=1800,
    )
    tg_should_fail = True
    tg_calls = 0
    probe_status = 500

    def fake_http(url: str, *_args: Any) -> monitor.HttpResponse:
        nonlocal tg_calls
        if "api.telegram.org" in url:
            tg_calls += 1
            return _resp(500, {"ok": False, "description": "internal"}) if tg_should_fail else _resp(200, {"ok": True})
        return _resp(probe_status, "err" if probe_status != 200 else "ok")

    # Initial DOWN alert fails to deliver -> last_alert_at stays None.
    monitor.run_once(
        [target],
        state_file,
        telegram_bot_token="tok",
        telegram_chat_id="1",
        http_request=fake_http,
        now_fn=clock.time,
        monotonic_fn=clock.monotonic,
    )
    st = monitor.load_state(state_file)["targets"]["WeAI"]
    assert st["status"] == "DOWN"
    assert st["last_alert_at"] is None
    assert tg_calls == 1

    # Next tick (still within 30m cooldown) MUST retry immediately and succeed.
    clock.advance(120)
    tg_should_fail = False
    events = monitor.run_once(
        [target],
        state_file,
        telegram_bot_token="tok",
        telegram_chat_id="1",
        http_request=fake_http,
        now_fn=clock.time,
        monotonic_fn=clock.monotonic,
    )
    assert [e.kind for e in events] == ["STILL_DOWN"]
    assert tg_calls == 2
    assert monitor.load_state(state_file)["targets"]["WeAI"]["last_alert_at"] == clock.time()

    # Recovery alert failure keeps status DOWN so it retries next tick.
    clock.advance(120)
    probe_status = 200
    tg_should_fail = True
    monitor.run_once(
        [target],
        state_file,
        telegram_bot_token="tok",
        telegram_chat_id="1",
        http_request=fake_http,
        now_fn=clock.time,
        monotonic_fn=clock.monotonic,
    )
    assert monitor.load_state(state_file)["targets"]["WeAI"]["status"] == "DOWN"

    # Next tick delivers recovery alert and flips status to UP.
    clock.advance(120)
    tg_should_fail = False
    events = monitor.run_once(
        [target],
        state_file,
        telegram_bot_token="tok",
        telegram_chat_id="1",
        http_request=fake_http,
        now_fn=clock.time,
        monotonic_fn=clock.monotonic,
    )
    assert [e.kind for e in events] == ["RECOVERED"]
    assert monitor.load_state(state_file)["targets"]["WeAI"]["status"] == "UP"


def test_telegram_429_retry_with_jitter_succeeds() -> None:
    responses = [
        _resp(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 1}}),
        _resp(200, {"ok": True}),
    ]
    sleeps: list[float] = []
    calls = 0

    def fake_http(*_args: Any) -> monitor.HttpResponse:
        nonlocal calls
        resp = responses[calls]
        calls += 1
        return resp

    ok, err = monitor.send_telegram_alert(
        "123:secret",
        "456",
        "hello",
        http_request=fake_http,
        sleep_fn=sleeps.append,
        jitter_ms_fn=lambda: 150,
    )
    assert ok is True
    assert err is None
    assert calls == 2
    assert sleeps == [1.15]


def test_telegram_429_stops_when_retry_exceeds_budget() -> None:
    sleeps: list[float] = []
    calls = 0

    def fake_http(*_args: Any) -> monitor.HttpResponse:
        nonlocal calls
        calls += 1
        return _resp(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 10}})

    ok, err = monitor.send_telegram_alert(
        "123:secret",
        "456",
        "hello",
        http_request=fake_http,
        sleep_fn=sleeps.append,
        jitter_ms_fn=lambda: 50,
    )
    assert ok is False
    assert "budget" in (err or "")
    assert calls == 1
    assert sleeps == []


def test_discord_429_retry_succeeds_on_204() -> None:
    responses = [
        _resp(429, {"retry_after": 1.0}),
        _resp(204, b""),
    ]
    sleeps: list[float] = []
    calls = 0

    def fake_http(*_args: Any) -> monitor.HttpResponse:
        nonlocal calls
        resp = responses[calls]
        calls += 1
        return resp

    ok, err = monitor.send_discord_alert(
        "https://discord.com/api/webhooks/1/secret",
        "test",
        http_request=fake_http,
        sleep_fn=sleeps.append,
        jitter_ms_fn=lambda: 100,
    )
    assert ok is True
    assert err is None
    assert calls == 2
    assert sleeps == [1.1]


def test_load_targets_and_env_file(tmp_path: Path) -> None:
    cfg = tmp_path / "targets.json"
    cfg.write_text(
        json.dumps(
            {
                "targets": [
                    {"name": "Active", "url": "https://weai.ducnq.io.vn/health", "enabled": True},
                    {"name": "Disabled", "url": "https://dev-mini-hermes.ducnq.io.vn/health", "enabled": False},
                ]
            }
        ),
        encoding="utf-8",
    )
    targets = monitor.load_targets(cfg)
    assert [t.name for t in targets] == ["Active"]

    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text(
        json.dumps([{"name": "Bad", "url": "file:///etc/passwd"}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid URL"):
        monitor.load_targets(bad_cfg)

    env_path = tmp_path / ".env"
    env_path.write_text(
        '# comment\nexport TELEGRAM_BOT_TOKEN="abc"\nTELEGRAM_CHAT_ID=123\n',
        encoding="utf-8",
    )
    parsed = monitor.load_env_file(env_path)
    assert parsed == {"TELEGRAM_BOT_TOKEN": "abc", "TELEGRAM_CHAT_ID": "123"}


def test_corrupt_state_file_recovers_cleanly(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    state_file.write_text("{corrupt json", encoding="utf-8")
    loaded = monitor.load_state(state_file)
    assert loaded == {"version": monitor.STATE_VERSION, "targets": {}}
