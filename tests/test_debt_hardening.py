"""Regression tests for stale-element click retry, quoted model selector, multi-window skip, and diagnostics."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from gemini_auto_approver.app_health import _newest_diagnostic_log
from gemini_auto_approver.approver import MacGeminiApprover
from gemini_auto_approver.approver_actions import execute_approval
from gemini_auto_approver.approver_state import ApproverConfig
from gemini_auto_approver.card_guards import is_excluded_approval_button
from gemini_auto_approver.card_matcher import extract_selected_model
from gemini_auto_approver.macos_ax import NativeAXRuntime


def test_extract_selected_model_matches_quoted_axbutton_title() -> None:
    assert (
        extract_selected_model('- [5] AXButton "Helium" [id=tab_stop_model_selector actions=press]')
        == "helium"
    )
    assert (
        extract_selected_model('- [5] AXButton "Neon，选择模型" [id=tab_stop_model_selector actions=press]')
        == "neon"
    )
    assert (
        extract_selected_model('- [5] AXButton "Carbon, Select model" [id=tab_stop_model_selector actions=press]')
        == "carbon"
    )


def test_execute_approval_retries_once_on_stale_element_error() -> None:
    cfg = ApproverConfig(verify_dismissal=False, guard_model_downgrade=False)
    clicks: list[str] = []
    queries = 0

    class FakeBackend:
        def click(self, token: str) -> dict[str, Any]:
            clicks.append(token)
            if len(clicks) == 1:
                return {"error": "AXPress failed (code=-25202)"}
            return {"ok": True}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            nonlocal queries
            queries += 1
            return {
                "snapshot_id": "s2",
                "tree_markdown": (
                    '- [0] AXWindow "Gemini - Chat"\n'
                    "  - AXGroup (Run command)\n"
                    '    - [1] AXButton "Cancel" [actions=press]\n'
                    '    - [2] AXButton "Allow" [actions=press]'
                ),
                "truncated": False,
            }

    approver = SimpleNamespace(config=cfg, backend=FakeBackend(), _sleep=lambda _s: None)
    action = execute_approval(
        approver,
        pid=100,
        wid=0,
        token="s1:2",
        label="allow",
        chat_id=None,
        window_title="Chat",
        via_sidebar=False,
        dry_run=False,
        require_local=False,
        before_click=None,
    )
    assert action.clicked is True
    assert action.error is None
    assert action.element_token == "s2:2"
    assert clicks == ["s1:2", "s2:2"]
    assert queries == 1


def test_execute_approval_stale_retry_aborts_if_sidebar_app_becomes_frontmost() -> None:
    cfg = ApproverConfig(verify_dismissal=False, guard_model_downgrade=False)
    clicks: list[str] = []

    class FakeBackend:
        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": [{"pid": 100, "active": True}]}

        def click(self, token: str) -> dict[str, Any]:
            clicks.append(token)
            return {"error": "AXPress failed (code=-25202)"}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            raise AssertionError("Should not re-query when app is frontmost during sidebar retry")

    approver = SimpleNamespace(config=cfg, backend=FakeBackend(), _sleep=lambda _s: None)
    action = execute_approval(
        approver,
        pid=100,
        wid=0,
        token="s1:2",
        label="allow",
        chat_id="c_1",
        window_title="Chat",
        via_sidebar=True,
        dry_run=False,
        require_local=False,
        before_click=None,
    )
    assert action.clicked is False
    assert action.error == "AXPress failed (code=-25202)"
    assert clicks == ["s1:2"]


def test_execute_approval_stale_retry_respects_model_downgrade_guard() -> None:
    windows = {"windows": [{"pid": 100, "window_id": 0, "layer": 0, "bounds": {"width": 1200}}]}

    class FakeBackend:
        def __init__(self) -> None:
            self.calls = 0
            self.clicks: list[str] = []

        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return windows

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": [{"pid": 100, "active": False}]}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                return {
                    "snapshot_id": "s1",
                    "tree_markdown": (
                        '- [0] AXWindow "Gemini - Demo"\n'
                        '  - [1] AXButton "Neon" [id=tab_stop_model_selector actions=press]\n'
                        "  - AXGroup (Run command)\n"
                        '    - [2] AXButton "Cancel" [actions=press]\n'
                        '    - [3] AXButton "Allow" [actions=press]'
                    ),
                    "truncated": False,
                }
            return {
                "snapshot_id": "s2",
                "tree_markdown": (
                    '- [0] AXWindow "Gemini - Demo"\n'
                    '  - [1] AXButton "Helium" [id=tab_stop_model_selector actions=press]\n'
                    "  - AXGroup (Run command)\n"
                    '    - [2] AXButton "Cancel" [actions=press]\n'
                    '    - [3] AXButton "Allow" [actions=press]'
                ),
                "truncated": False,
            }

        def click(self, token: str) -> dict[str, Any]:
            self.clicks.append(token)
            return {"error": "AXPress failed (code=-25202)"}

    backend = FakeBackend()
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)
    result = approver.scan_and_approve_once()
    assert len(result.actions) == 1
    assert result.actions[0].clicked is False
    assert result.actions[0].error == "model_downgraded_to_helium"
    assert backend.clicks == ["s1:3"]


def test_execute_approval_refused_without_error_key_does_not_stringify_none() -> None:
    cfg = ApproverConfig(verify_dismissal=False)

    class FakeBackend:
        def click(self, token: str) -> dict[str, Any]:
            return {"refused": True}

    approver = SimpleNamespace(config=cfg, backend=FakeBackend(), _sleep=lambda _s: None)
    action = execute_approval(
        approver,
        pid=100,
        wid=0,
        token="s1:2",
        label="allow",
        chat_id=None,
        window_title="Chat",
        via_sidebar=False,
        dry_run=False,
        require_local=False,
        before_click=None,
    )
    assert action.clicked is False
    assert action.error == "refused"


def test_secondary_window_unavailable_does_not_stall_when_primary_window_is_readable() -> None:
    class TwoWindowBackend:
        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {
                "windows": [
                    {"pid": 100, "window_id": 0, "layer": 0, "bounds": {"width": 1200}},
                    {"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 600}},
                ]
            }

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": [{"pid": 100, "active": False}]}

        def get_window_state(self, *, window_id: int, **kwargs: Any) -> dict[str, Any] | None:
            if window_id == 0:
                return {"snapshot_id": "s1", "tree_markdown": '- [0] AXWindow "Gemini - Chat"', "truncated": False}
            return None

        def click(self, token: str) -> dict[str, Any]:
            return {"ok": True}

    sleeps: list[float] = []
    approver = MacGeminiApprover(
        ApproverConfig(verify_dismissal=False),
        backend=TwoWindowBackend(),
        sleep_fn=sleeps.append,
    )
    res = approver.scan_and_approve_once()
    assert res.windows_scanned == 2
    assert res.skipped_reasons == ["secondary_window_unavailable"]

    approver.watch(interval=2.0, max_iterations=3)
    assert sleeps == [2.0, 2.0]


def test_watch_default_max_backoff_capped_at_15_seconds() -> None:
    class StalledBackend:
        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
            return None

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
            return None

        def get_window_state(self, **kwargs: Any) -> dict[str, Any] | None:
            return None

        def click(self, token: str) -> dict[str, Any] | None:
            return None

    sleeps: list[float] = []
    approver = MacGeminiApprover(ApproverConfig(), backend=StalledBackend(), sleep_fn=sleeps.append)
    approver.watch(interval=3.0, max_iterations=5)
    assert sleeps == [6.0, 12.0, 15.0, 15.0]


def test_native_ax_runtime_helpers_use_live_ffi_property() -> None:
    rt = NativeAXRuntime(ffi=SimpleNamespace())  # type: ignore[arg-type]
    rt._ffi = SimpleNamespace(
        _ax_attr=lambda elem, attr: 100 if elem == 1 and attr == "AXChildren" else None,
        _is_cf_array=lambda ref: ref == 100,
        _array_count=lambda _ref: 2,
        _array_item=lambda _ref, idx: 20 + idx,
        _ax_str=lambda elem, attr: (
            "AXStaticText"
            if elem == 20 and attr == "AXRole"
            else "Run tool?"
            if elem == 20 and attr == "AXValue"
            else "AXButton"
            if elem == 21 and attr == "AXRole"
            else ""
        ),
        _release=lambda _ref: None,
    )
    assert rt._ax_child_static_text(1) == "Run tool?"
    assert rt._ax_card_group_label(1) == "Run tool?"


def test_newest_diagnostic_log_ignores_vanished_file_on_stat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = tmp_path / "diagnostic-1.log"
    vanished = tmp_path / "diagnostic-2.log"
    good.write_text("ok\n", encoding="utf-8")
    vanished.write_text("gone\n", encoding="utf-8")

    orig_stat = Path.stat

    def flaky_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == vanished:
            raise FileNotFoundError("rotated away")
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)
    assert _newest_diagnostic_log(tmp_path) == good
    assert is_excluded_approval_button('AXButton (Neon) [id=tab_stop_model_selector]', "neon") is True


def test_execute_approval_verify_retries_once_when_card_finishes_animating_out() -> None:
    cfg = ApproverConfig(verify_dismissal=True, verify_delay_seconds=0.3)
    sleeps: list[float] = []
    reads = 0

    class SlowDismissBackend:
        def click(self, token: str) -> dict[str, Any]:
            return {"ok": True}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            nonlocal reads
            reads += 1
            if reads == 1:
                return {
                    "snapshot_id": "s1",
                    "tree_markdown": (
                        '- [0] AXWindow "Gemini"\n'
                        "  - AXGroup (Run)\n"
                        '    - [1] AXButton "Cancel" [actions=press]\n'
                        '    - [2] AXButton "Allow" [actions=press]'
                    ),
                    "truncated": False,
                }
            return {"snapshot_id": "s2", "tree_markdown": '- [0] AXWindow "Gemini"', "truncated": False}

    approver = SimpleNamespace(config=cfg, backend=SlowDismissBackend(), _sleep=sleeps.append)
    action = execute_approval(
        approver,
        pid=100,
        wid=0,
        token="s0:2",
        label="allow",
        chat_id=None,
        window_title="Gemini",
        via_sidebar=False,
        dry_run=False,
        require_local=False,
        before_click=None,
    )
    assert action.clicked is True
    assert action.verified_dismissed is True
    assert reads == 2
    assert sleeps == [0.3, 0.3]
