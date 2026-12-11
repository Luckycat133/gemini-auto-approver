"""Offline CLI tests for gemini-auto-approve."""

from __future__ import annotations

import json

from test_approver import MockAXBackend, _make_state

from gemini_auto_approver import cli


def test_cli_once_dry_run_json(capsys):
    backend = MockAXBackend(_make_state(title="Scheduled"))
    exit_code = cli.main(["once", "--dry-run", "--json", "--no-verify"], backend=backend)
    assert exit_code == 0
    assert backend.clicks == []
    payload = json.loads(capsys.readouterr().out)
    assert payload["windows_scanned"] == 1
    assert payload["matched_count"] == 1
    assert payload["approved_count"] == 0
    assert payload["actions"][0]["dry_run"] is True


def test_cli_once_approves_text_output(capsys):
    backend = MockAXBackend(_make_state(title="Scheduled"))
    exit_code = cli.main(["once", "--no-verify"], backend=backend)
    assert exit_code == 0
    assert backend.clicks == [21]
    out = capsys.readouterr().out
    assert "APPROVED" in out
    assert "1 approved" in out


def test_cli_watch_delegates_interval_and_dry_run(monkeypatch):
    captured: dict[str, object] = {}

    def fake_watch(self, *, interval, dry_run, target_chat_id, on_scan, **_kwargs):
        captured["interval"] = interval
        captured["dry_run"] = dry_run
        captured["target_chat_id"] = target_chat_id
        on_scan(self.scan_and_approve_once(target_chat_id=target_chat_id, dry_run=dry_run))
        return 0

    monkeypatch.setattr(cli.MacGeminiApprover, "watch", fake_watch)
    backend = MockAXBackend(_make_state(title="Scheduled"))
    exit_code = cli.main(["watch", "--interval", "2.5", "--dry-run", "--no-verify"], backend=backend)
    assert exit_code == 0
    assert captured["interval"] == 2.5
    assert captured["dry_run"] is True
    assert backend.clicks == []


def test_cli_doctor_trusted_and_untrusted(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "check_accessibility_status",
        lambda app_name="Gemini", bundle_id=None: {
            "platform": "darwin",
            "macos": True,
            "runtime_loaded": True,
            "accessibility_trusted": True,
            "app_name": app_name,
            "bundle_id": bundle_id,
            "app_pids": [1234],
            "window_count": 1,
            "ready": True,
        },
    )
    assert cli.main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ready"] is True

    monkeypatch.setattr(
        cli,
        "check_accessibility_status",
        lambda app_name="Gemini", bundle_id=None: {
            "platform": "darwin",
            "macos": True,
            "runtime_loaded": True,
            "accessibility_trusted": False,
            "app_name": app_name,
            "bundle_id": bundle_id,
            "app_pids": [],
            "window_count": 0,
            "ready": False,
        },
    )
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "NOT READY" in out
    assert "System Settings" in out
