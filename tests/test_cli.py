"""Offline CLI tests for gemini-auto-approve."""

from __future__ import annotations

import json

from test_approver_matching import MockAXBackend, _make_state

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


def test_cli_flags_override_config_backend_and_app_and_apply_to_doctor(tmp_path, monkeypatch, capsys):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "backend": "cua-driver",
                "app_name": "Gemini Canary",
                "bundle_id": "com.google.GeminiCanary",
            }
        ),
        encoding="utf-8",
    )
    seen: list[tuple[str, str | None]] = []

    def fake_status(app_name="Gemini", bundle_id=None):
        seen.append((app_name, bundle_id))
        return {
            "platform": "darwin",
            "macos": True,
            "runtime_loaded": True,
            "accessibility_trusted": True,
            "app_name": app_name,
            "bundle_id": bundle_id,
            "app_pids": [1],
            "window_count": 1,
            "ready": True,
        }

    monkeypatch.setattr(cli, "check_accessibility_status", fake_status)

    # Explicit --backend=native overrides config's backend=cua-driver, while doctor uses config's app_name/bundle_id.
    assert cli.main(["doctor", "--config", str(cfg_file), "--backend=native", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["app_name"] == "Gemini Canary"
    assert data["bundle_id"] == "com.google.GeminiCanary"
    assert seen[-1] == ("Gemini Canary", "com.google.GeminiCanary")

    # Explicit --app Gemini overrides config's app_name="Gemini Canary".
    assert cli.main(["doctor", "--config", str(cfg_file), "--backend", "native", "--app", "Gemini", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["app_name"] == "Gemini"
    assert seen[-1] == ("Gemini", "com.google.GeminiCanary")


def test_cli_config_load_errors_use_parser_error(tmp_path, capsys):
    import pytest

    missing = tmp_path / "missing.json"
    with pytest.raises(SystemExit, match="2"):
        cli.main(["once", "--config", str(missing)])
    assert "Failed to load config file" in capsys.readouterr().err

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        cli.main(["once", "--config", str(bad_json)])
    assert "Failed to load config file" in capsys.readouterr().err

    non_obj = tmp_path / "list.json"
    non_obj.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        cli.main(["once", "--config", str(non_obj)])
    assert "Failed to load config file" in capsys.readouterr().err


def test_cli_load_config_file_rejects_max_bytes_and_symlinks(tmp_path):
    import pytest

    from gemini_auto_approver.approver_state import SymlinkSecurityError

    oversized = tmp_path / "large.json"
    oversized.write_text(json.dumps({"pad": "x" * 128}), encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds max size"):
        cli.load_config_file(oversized, max_bytes=32)

    target = tmp_path / "real.json"
    target.write_text(json.dumps({"backend": "native"}), encoding="utf-8")
    symlink_cfg = tmp_path / "link.json"
    symlink_cfg.symlink_to(target)
    with pytest.raises(SymlinkSecurityError, match="symlinked config file"):
        cli.load_config_file(symlink_cfg)

    nested_dir = tmp_path / "nested"
    nested_dir.mkdir()
    symlink_parent = tmp_path / "sym_parent"
    symlink_parent.symlink_to(nested_dir)
    nested_cfg = symlink_parent / "config.json"
    nested_cfg.write_text(json.dumps({"backend": "native"}), encoding="utf-8")
    with pytest.raises(SymlinkSecurityError):
        cli.load_config_file(nested_cfg)


def test_cli_tuning_keys_and_interval_guard_and_clamping(tmp_path, monkeypatch, capsys):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "interval": None,
                "timeout_ms": 12345,
                "max_elements": 777,
                "max_sidebar_candidates": 5,
                "switch_delay_seconds": 0.25,
                "verify_delay_seconds": 0.5,
            }
        ),
        encoding="utf-8",
    )
    captured: dict[str, object] = {}

    def fake_watch(self, *, interval, dry_run, target_chat_id, on_scan, **_kwargs):
        captured["interval"] = interval
        captured["config"] = self.config
        return 0

    monkeypatch.setattr(cli.MacGeminiApprover, "watch", fake_watch)
    backend = MockAXBackend(_make_state(title="Scheduled"))
    assert cli.main(["watch", "--config", str(cfg_file)], backend=backend) == 0
    out = capsys.readouterr().out
    assert captured["interval"] == 3.0
    assert "interval=3.0s" in out
    cfg = captured["config"]
    assert cfg.timeout_ms == 12345
    assert cfg.max_elements == 777
    assert cfg.max_sidebar_candidates == 5
    assert cfg.switch_delay_seconds == 0.25
    assert cfg.verify_delay_seconds == 0.5

    # Clamps tiny interval >= 0.2 BEFORE printing banner.
    cfg_file.write_text(json.dumps({"interval": 0.05}), encoding="utf-8")
    assert cli.main(["watch", "--config", str(cfg_file)], backend=backend) == 0
    out = capsys.readouterr().out
    assert captured["interval"] == 0.2
    assert "interval=0.2s" in out

    # Invalid string interval falls back to 3.0 safely.
    cfg_file.write_text(json.dumps({"interval": "fast"}), encoding="utf-8")
    assert cli.main(["watch", "--config", str(cfg_file)], backend=backend) == 0
    assert captured["interval"] == 3.0

    # Non-positive / non-finite intervals are rejected cleanly.
    import pytest

    for bad_val in (0, -1.5, float("nan"), float("inf")):
        cfg_file.write_text(json.dumps({"interval": bad_val}), encoding="utf-8")
        with pytest.raises(SystemExit, match="2"):
            cli.main(["watch", "--config", str(cfg_file)], backend=backend)


def test_cli_emit_line_handles_broken_pipe(monkeypatch):
    def _raise_pipe(*_args, **_kwargs):
        raise BrokenPipeError("pipe closed")

    monkeypatch.setattr("builtins.print", _raise_pipe)
    cli._emit_line("hello", flush=True)


def test_cli_watch_throttles_warnings_per_reason_for_300s_across_clean_and_flapping_scans(monkeypatch, capsys):
    import re

    from gemini_auto_approver.approver import ApprovalAction, ScanResult

    ts_re = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] ")
    clock = [1000.0]
    monkeypatch.setattr(cli.time, "monotonic", lambda: clock[0])

    def fake_watch(self, *, interval, dry_run, target_chat_id, on_scan, **_kwargs):
        # t=1000: tree_truncated -> emitted
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["tree_truncated"]))
        # t=1010: immediate duplicate -> suppressed
        clock[0] = 1010.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["tree_truncated"]))
        # t=1020: intermittent clean scan -> must NOT reset throttle
        clock[0] = 1020.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=[]))
        # t=1030: tree_truncated after clean scan -> still suppressed (<300s)
        clock[0] = 1030.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["tree_truncated"]))
        # t=1040: window_state_unavailable flap -> emitted independently
        clock[0] = 1040.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["window_state_unavailable"]))
        # t=1050: alternating back to tree_truncated -> still suppressed (<300s)
        clock[0] = 1050.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["tree_truncated"]))
        # t=1060: window_state_unavailable again -> suppressed (<300s)
        clock[0] = 1060.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["window_state_unavailable"]))
        # t=1301: both reasons -> only tree_truncated has elapsed >=300s (1301-1000=301; 1301-1040=261)
        clock[0] = 1301.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["tree_truncated", "window_state_unavailable"]))
        # t=1341: window_state_unavailable has now elapsed >=300s -> emitted
        clock[0] = 1341.0
        on_scan(ScanResult(windows_scanned=1, skipped_reasons=["window_state_unavailable"]))
        # Approval action -> emitted with timestamp
        on_scan(
            ScanResult(
                windows_scanned=1,
                actions=[ApprovalAction(pid=1, window_id=2, element_token="s1:21", button_label="允许", clicked=True)],
            )
        )
        return 1

    monkeypatch.setattr(cli.MacGeminiApprover, "watch", fake_watch)
    backend = MockAXBackend(_make_state(title="Scheduled"))
    assert cli.main(["watch", "--interval", "1.0"], backend=backend) == 0
    lines = capsys.readouterr().out.splitlines()
    assert ts_re.match(lines[0]) and "watching Gemini" in lines[0]
    warn_lines = [line for line in lines if "WARNING: scan skipped (" in line]
    assert len(warn_lines) == 4
    assert "WARNING: scan skipped (tree_truncated)" in warn_lines[0]
    assert "WARNING: scan skipped (window_state_unavailable)" in warn_lines[1]
    assert "WARNING: scan skipped (tree_truncated)" in warn_lines[2]
    assert "WARNING: scan skipped (window_state_unavailable)" in warn_lines[3]
    assert all(ts_re.match(line) for line in warn_lines)
    action_header = [line for line in lines if "Scanned 1 window(s): 1 matched, 1 approved" in line]
    assert len(action_header) == 1
    assert ts_re.match(action_header[0])
