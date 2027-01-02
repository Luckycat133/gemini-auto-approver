"""Tests for machine-readable CLI contract and terminal non-approvable card reporting."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from test_approver_matching import MockAXBackend, _make_state

from gemini_auto_approver import cli
from gemini_auto_approver.approver import ApproverConfig, MacGeminiApprover
from gemini_auto_approver.approver_state import (
    STALL_SKIP_REASONS,
    TERMINAL_NON_APPROVABLE_SKIP_REASONS,
    WARNED_SKIP_REASONS,
    ScanResult,
    WatchWarningThrottler,
)
from gemini_auto_approver.card_guards import (
    TERMINAL_CARD_REASON_CLOSED_MANDATE,
    TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC,
    classify_terminal_card_payload,
    classify_terminal_non_approvable_card,
)
from gemini_auto_approver.card_matcher import find_approval_button, find_local_approval_button
from gemini_auto_approver.cli_contract import (
    ERROR_KINDS,
    JSON_SCHEMA_VERSION,
    ErrorKind,
    enrich_json_payload,
    format_error_envelope,
    validate_error_kind,
)


def test_error_kinds_enum_and_schema_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    expected = {
        "misuse",
        "config_invalid",
        "permission_denied",
        "ax_unavailable",
        "network",
        "upstream_changed",
        "interrupted",
        "unknown",
    }
    assert ERROR_KINDS == expected
    assert validate_error_kind(ErrorKind.MISUSE) == "misuse"
    assert validate_error_kind(None) is None
    with pytest.raises(ValueError, match="Unknown error_kind"):
        validate_error_kind("not_a_real_kind")

    enriched = enrich_json_payload({"ready": True}, error_kind=None)
    assert enriched["schema_version"] == JSON_SCHEMA_VERSION
    assert enriched["error_kind"] is None
    assert enriched["ready"] is True

    envelope = format_error_envelope("bad input", error_kind=ErrorKind.MISUSE)
    assert envelope == {
        "schema_version": 1,
        "ok": False,
        "error": "bad input",
        "error_kind": "misuse",
    }

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--json-schema-version"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == "1"
    assert captured.err == ""


def test_cli_json_schema_version_and_error_kind_across_subcommands_and_aliases(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. doctor & status alias --json (ready=True -> error_kind=None; untrusted -> permission_denied)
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
            "app_pids": [1],
            "window_count": 1,
            "ready": True,
        },
    )
    for cmd in ("doctor", "status"):
        assert cli.main([cmd, "--json"]) == 0
        cap = capsys.readouterr()
        data = json.loads(cap.out)
        assert data["schema_version"] == 1
        assert data["error_kind"] is None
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
    assert cli.main(["doctor", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == 1
    assert data["error_kind"] == "permission_denied"

    # 2. once / scan / approve aliases --json
    for cmd in ("once", "scan", "approve"):
        backend = MockAXBackend(_make_state(title="Scheduled"))
        assert cli.main([cmd, "--dry-run", "--json", "--no-verify"], backend=backend) == 0
        cap = capsys.readouterr()
        payload = json.loads(cap.out)
        assert payload["schema_version"] == 1
        assert payload["error_kind"] is None
        assert payload["matched_count"] == 1

    # 3. watch --json emits pure JSONL with schema_version + error_kind and routes auto-heal logs to stderr
    def fake_watch(self, *, interval, dry_run, target_chat_id, on_scan, **_kwargs):
        on_scan(ScanResult(windows_scanned=0, skipped_reasons=["ax_unavailable_or_no_windows"]))
        return 0

    monkeypatch.setattr(cli.MacGeminiApprover, "watch", fake_watch)
    backend = MockAXBackend(_make_state(title="Scheduled"))
    assert cli.main(["watch", "--json", "--dry-run"], backend=backend) == 0
    cap = capsys.readouterr()
    lines = [ln for ln in cap.out.splitlines() if ln.strip()]
    assert len(lines) == 1
    watch_row = json.loads(lines[0])
    assert watch_row["schema_version"] == 1
    assert watch_row["error_kind"] == "ax_unavailable"


def test_cli_strict_validation_and_non_tty_interactive_fail_fast(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    # 1. Non-TTY stdin with --interactive fails fast with exit 2 (misuse)
    fake_stdin = io.StringIO("")
    monkeypatch.setattr("sys.stdin", fake_stdin)
    with pytest.raises(SystemExit) as exc:
        cli.main(["once", "--interactive"])
    assert exc.value.code == 2
    assert "TTY" in capsys.readouterr().err

    # --interactive + --json fails fast with JSON misuse envelope on stdout and exit 2
    with pytest.raises(SystemExit) as exc:
        cli.main(["once", "--interactive", "--json"])
    assert exc.value.code == 2
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["schema_version"] == 1
    assert err_payload["ok"] is False
    assert err_payload["error_kind"] == "misuse"

    # 2. Empty string path/option flags rejected with exit 2
    for bad_argv in (
        ["once", "--config", "", "--json"],
        ["once", "--config", "   ", "--json"],
        ["once", "--app", "", "--json"],
        ["once", "--bundle-id", "  ", "--json"],
        ["once", "--chat-id", "", "--json"],
    ):
        with pytest.raises(SystemExit) as exc:
            cli.main(bad_argv)
        assert exc.value.code == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["error_kind"] == "misuse"
        assert payload["schema_version"] == 1

    # 3. Missing config with --json emits config_invalid envelope on pure stdout
    missing = tmp_path / "does_not_exist.json"
    with pytest.raises(SystemExit) as exc:
        cli.main(["once", "--config", str(missing), "--json"])
    assert exc.value.code == 2
    cap = capsys.readouterr()
    payload = json.loads(cap.out)
    assert payload["error_kind"] == "config_invalid"
    assert cap.err == ""

    # 4. NaN / Inf CLI --interval and --max-backoff rejected with exit 2 and JSON misuse envelope
    backend = MockAXBackend(_make_state(title="Scheduled"))
    for flag, val in (("--interval", "nan"), ("--interval", "inf"), ("--max-backoff", "nan"), ("--max-backoff", "-1")):
        with pytest.raises(SystemExit) as exc:
            cli.main(["watch", flag, val, "--json"], backend=backend)
        assert exc.value.code == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["error_kind"] == "misuse"


@pytest.mark.parametrize(
    ("marker", "expected_reason", "expected_error_kind"),
    [
        ("RemyClosedMandateCard", TERMINAL_CARD_REASON_CLOSED_MANDATE, None),
        ("workspaceDeniedByEecc", TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC, "permission_denied"),
    ],
)
def test_terminal_closed_mandate_and_enterprise_eecc_cards_classified_and_never_clicked(
    marker: str,
    expected_reason: str,
    expected_error_kind: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tree = (
        '- [0] AXWindow "Gemini - Enterprise Task"\n'
        f"  - AXGroup ({marker})\n"
        '    - AXStaticText = "Allow Gemini on your machine?"\n'
        '    - [1] AXButton "Cancel" [actions=press]\n'
        '    - [2] AXButton "Allow" [actions=press]\n'
    )
    assert classify_terminal_non_approvable_card(tree) == expected_reason
    assert find_approval_button(tree, "s1", approve_all_buttons=True) is None
    assert find_local_approval_button(tree, "s1", approve_all_buttons=True) is None

    class TerminalBackend:
        def __init__(self) -> None:
            self.clicks: list[str] = []

        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"windows": [{"pid": 1, "window_id": 0, "layer": 0, "bounds": {"width": 1200}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": [{"pid": 1, "active": False}]}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            return {"snapshot_id": "s1", "tree_markdown": tree, "truncated": False}

        def click(self, token: str) -> dict[str, Any]:
            self.clicks.append(token)
            return {"ok": True}

    backend = TerminalBackend()
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)
    res = approver.scan_and_approve_once()
    assert res.actions == []
    assert backend.clicks == []
    assert res.skipped_reasons == [expected_reason]
    assert expected_reason in TERMINAL_NON_APPROVABLE_SKIP_REASONS
    assert expected_reason in WARNED_SKIP_REASONS
    assert expected_reason not in STALL_SKIP_REASONS

    # WatchWarningThrottler surfaces terminal reasons explicitly
    throttler = WatchWarningThrottler(cooldown_seconds=300.0)
    assert throttler.due_reasons(res.skipped_reasons, now=1.0) == (expected_reason,)

    # CLI once --json reports explicit skipped_reasons and appropriate error_kind
    assert cli.main(["once", "--json", "--no-verify"], backend=backend) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["skipped_reasons"] == [expected_reason]
    assert payload["error_kind"] == expected_error_kind


def test_classify_terminal_card_payload_handles_structured_web_and_hybrid_dicts() -> None:
    assert classify_terminal_card_payload({"cardType": "RemyClosedMandateCard"}) == "closed_mandate_card"
    assert classify_terminal_card_payload({"meta": {"workspaceDeniedByEecc": True}}) == "enterprise_denied_eecc"
    assert classify_terminal_card_payload({"meta": {"workspaceDeniedByEecc": False}}) is None
    assert classify_terminal_card_payload({"cardType": "NormalApprovalCard", "items": ["Allow", "Cancel"]}) is None


def test_sidebar_settle_stops_immediately_on_terminal_non_approvable_card() -> None:
    main_tree = (
        '- [0] AXWindow "Gemini - Main"\n'
        '  - [10] AXButton ("Enterprise", needs attention) [id=sidebar.conversation.c_ent actions=[press]]\n'
    )
    ent_tree = (
        '- [0] AXWindow "Gemini - Enterprise"\n'
        "  - AXGroup (workspaceDeniedByEecc)\n"
        '    - [20] AXButton "Cancel" [actions=press]\n'
        '    - [21] AXButton "Allow" [actions=press]\n'
    )

    class SidebarTerminalBackend:
        def __init__(self) -> None:
            self.queries = 0
            self.clicks: list[str] = []

        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"windows": [{"pid": 1, "window_id": 0, "layer": 0, "bounds": {"width": 1200}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": [{"pid": 1, "active": False}]}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            self.queries += 1
            tree = main_tree if self.queries == 1 else ent_tree
            return {"snapshot_id": f"s{self.queries}", "tree_markdown": tree, "truncated": False}

        def click(self, token: str) -> dict[str, Any]:
            self.clicks.append(token)
            return {"ok": True}

    backend = SidebarTerminalBackend()
    approver = MacGeminiApprover(
        ApproverConfig(verify_dismissal=False, switch_delay_seconds=0.5, restore_tab=False, require_local_context=True),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once()
    assert res.actions == []
    # Only clicked sidebar row once; never clicked approval button; stopped settling after 1 post-switch query
    assert backend.clicks == ["s1:10"]
    assert backend.queries == 2
    assert "enterprise_denied_eecc" in res.skipped_reasons
    assert "candidate_missing_local_machine_context" not in res.skipped_reasons
