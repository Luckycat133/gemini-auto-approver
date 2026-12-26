"""Unit tests for the macOS Gemini.app iRPC self-heal watchdog."""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from gemini_auto_approver import app_health
from gemini_auto_approver.app_health import GeminiAppHealthMonitor

_REG_FAIL = "[RemoteControl] RegisterDevice failed: domain=com.google.iRPC.Error code=14"
_POLL_FAIL = "DeepResearchPollingService: Polling error: domain=com.google.iRPC.Error code=14"
_REG_OK = "[RemoteControl] Device registered successfully"


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y%m%d-%H%M%S.000")


def _write_log(tmp_path: Path, lines: list[str], name: str = "diagnostic20261221-220000-TEST.log") -> Path:
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_healthy_log_after_recovery_does_not_restart(tmp_path: Path) -> None:
    base = datetime(2026, 12, 21, 22, 30, 0)
    _write_log(
        tmp_path,
        [
            f"{_fmt(base - timedelta(minutes=20))} {_REG_FAIL}",
            f"{_fmt(base - timedelta(minutes=10))} {_REG_FAIL}",
            f"{_fmt(base - timedelta(minutes=2))} {_REG_OK}",
        ],
    )
    restarted: list[bool] = []
    mon = GeminiAppHealthMonitor(
        log_dir=tmp_path,
        is_frontmost_fn=lambda: False,
        is_online_fn=lambda: True,
        is_running_fn=lambda: True,
        restart_fn=lambda: restarted.append(True) or True,
        now_fn=lambda: base.timestamp(),
        monotonic_fn=lambda: 100.0,
    )
    res = mon.maybe_heal(force=True)
    assert res.status == "healthy"
    assert res.restarted is False
    assert restarted == []


def test_persistent_register_device_code14_triggers_background_restart_and_cooldown(tmp_path: Path) -> None:
    base = datetime(2026, 12, 21, 22, 30, 0)
    _write_log(
        tmp_path,
        [
            f"{_fmt(base - timedelta(minutes=12))} {_REG_FAIL}",
            f"{_fmt(base - timedelta(minutes=2))} {_REG_FAIL}",
        ],
    )
    clock = [100.0]
    restarts = [0]

    def _do_restart() -> bool:
        restarts[0] += 1
        return True

    mon = GeminiAppHealthMonitor(
        log_dir=tmp_path,
        check_interval_seconds=60.0,
        cooldown_seconds=1800.0,
        is_frontmost_fn=lambda: False,
        is_online_fn=lambda: True,
        is_running_fn=lambda: True,
        restart_fn=_do_restart,
        now_fn=lambda: base.timestamp(),
        monotonic_fn=lambda: clock[0],
    )

    first = mon.maybe_heal()
    assert first.status == "restarted"
    assert first.restarted is True
    assert first.register_failures == 2
    assert restarts[0] == 1

    # Within check_interval -> skipped
    clock[0] = 130.0
    assert mon.maybe_heal().status == "skipped"

    # Past check_interval but within cooldown -> cooldown, no second restart
    clock[0] = 200.0
    cooled = mon.maybe_heal()
    assert cooled.status == "cooldown"
    assert restarts[0] == 1

    # Past cooldown -> allowed again
    clock[0] = 2000.0
    again = mon.maybe_heal()
    assert again.status == "restarted"
    assert restarts[0] == 2


def test_polling_code14_storm_triggers_restart_only_when_spanning_min_duration(tmp_path: Path) -> None:
    base = datetime(2026, 12, 21, 22, 30, 0)
    lines = [f"{_fmt(base - timedelta(seconds=150 - i * 30))} {_POLL_FAIL}" for i in range(6)]
    _write_log(tmp_path, lines)
    mon = GeminiAppHealthMonitor(
        log_dir=tmp_path,
        is_frontmost_fn=lambda: False,
        is_online_fn=lambda: True,
        is_running_fn=lambda: True,
        restart_fn=lambda: True,
        now_fn=lambda: base.timestamp(),
        monotonic_fn=lambda: 100.0,
    )
    res = mon.maybe_heal(force=True)
    assert res.status == "restarted"
    assert res.total_failures == 6


def test_defers_when_frontmost_or_offline_or_stale(tmp_path: Path) -> None:
    base = datetime(2026, 12, 21, 22, 30, 0)
    _write_log(
        tmp_path,
        [
            f"{_fmt(base - timedelta(minutes=11))} {_REG_FAIL}",
            f"{_fmt(base - timedelta(minutes=1))} {_REG_FAIL}",
        ],
    )
    frontmost = [True]
    online = [True]
    restarts = [0]
    mon = GeminiAppHealthMonitor(
        log_dir=tmp_path,
        is_frontmost_fn=lambda: frontmost[0],
        is_online_fn=lambda: online[0],
        is_running_fn=lambda: True,
        restart_fn=lambda: (restarts.__setitem__(0, restarts[0] + 1) or True),
        now_fn=lambda: base.timestamp(),
        monotonic_fn=lambda: 100.0,
    )

    assert mon.maybe_heal(force=True).status == "deferred_frontmost"
    frontmost[0] = False
    online[0] = False
    assert mon.maybe_heal(force=True).status == "deferred_offline"
    assert restarts[0] == 0

    stale_mon = GeminiAppHealthMonitor(
        log_dir=tmp_path,
        is_frontmost_fn=lambda: False,
        is_online_fn=lambda: True,
        is_running_fn=lambda: True,
        restart_fn=lambda: True,
        now_fn=lambda: (base + timedelta(minutes=20)).timestamp(),
        monotonic_fn=lambda: 100.0,
    )
    stale_res = stale_mon.maybe_heal(force=True)
    assert stale_res.status == "healthy"
    assert stale_res.reason == "stale_errors_only"


def test_process_probe_timeout_bundle_id_validation_and_symlink_log_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _timeout_run(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(["pgrep", "-x", "Gemini"], 5.0)

    monkeypatch.setattr(app_health.subprocess, "run", _timeout_run)
    assert app_health._default_is_process_running("Gemini") is False
    assert app_health._default_is_process_running("Gemini", on_error_return=True) is True

    with pytest.raises(ValueError, match="Invalid macOS bundle identifier"):
        app_health.default_restart_gemini_app('com.google.Gemini" & do shell script "id')

    with pytest.raises(ValueError, match="Invalid macOS bundle identifier"):
        GeminiAppHealthMonitor(log_dir=tmp_path, bundle_id="../bad")

    outside = tmp_path / "outside.log"
    outside.write_text("20261221-222900.000 " + _REG_FAIL + "\n", encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "diagnostic20261221-222900.log").symlink_to(outside)
    mon = GeminiAppHealthMonitor(log_dir=logs)
    assert mon.inspect_log()[0] is False
    assert mon.inspect_log()[4] == "no_diagnostic_log"


def test_default_restart_gemini_app_still_sends_pkill_on_pgrep_timeout(monkeypatch):
    calls: list[list[str]] = []

    def _fake_run(cmd, *args, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["pgrep", "-x"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5.0)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(app_health.subprocess, "run", _fake_run)
    ok = app_health.default_restart_gemini_app(sleep_fn=lambda _s: None)
    assert ok is True
    assert any(c[:3] == ["pkill", "-TERM", "-x"] for c in calls)
