"""Tests for the Neon/Carbon -> Helium model-downgrade protection guard."""

from __future__ import annotations

import logging
from typing import Any

from gemini_auto_approver.approver import MacGeminiApprover
from gemini_auto_approver.approver_actions import build_window_query
from gemini_auto_approver.approver_state import ApproverConfig
from gemini_auto_approver.card_matcher import extract_selected_model
from gemini_auto_approver.cli import _config_from_args, build_parser


class _FakeBackend:
    def __init__(self, windows_payload: dict[str, Any], snapshots: list[tuple[str, str]]) -> None:
        self._windows_payload = windows_payload
        self._snapshots = list(snapshots)
        self._idx = 0
        self.clicks: list[str] = []

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
        return self._windows_payload

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
        return {"apps": [{"pid": 100, "active": False}]}

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str,
        max_elements: int,
        timeout_ms: int,
    ) -> dict[str, Any]:
        if self._idx < len(self._snapshots):
            snap, tree = self._snapshots[self._idx]
            self._idx += 1
        else:
            snap, tree = self._snapshots[-1]
        return {"snapshot_id": snap, "tree_markdown": tree, "truncated": False}

    def click(self, element_token: str) -> dict[str, Any]:
        self.clicks.append(element_token)
        return {"ok": True}


def _tree(title: str, model_line: str | None, with_card: bool = True) -> str:
    lines = [
        f'- [1] AXWindow "{title}"',
        '  - [2] AXButton (sidebar row) [id=sidebar.conversation.c_demo actions=[press]]',
    ]
    if model_line:
        lines.append(f"  - [3] {model_line}")
    if with_card:
        lines.extend(
            [
                "  - [4] AXGroup (Approve action)",
                "    - [5] AXStaticText (Allow access to folder on your machine)",
                "    - [6] AXButton (Cancel) [actions=[press]]",
                "    - [7] AXButton (Allow) [actions=[press]]",
            ]
        )
    return "\n".join(lines)


def test_extract_selected_model_zh_en_and_custom_actions() -> None:
    assert (
        extract_selected_model(
            'AXButton (Neon，选择模型) [id=tab_stop_model_selector '
            'help="下一个模型 (⇧⌘])" actions=[press] custom_actions=["Neon"]}'
        )
        == "neon"
    )
    assert (
        extract_selected_model(
            'AXButton (Carbon，选择模型) [id=tab_stop_model_selector custom_actions=["Carbon"]}'
        )
        == "carbon"
    )
    assert (
        extract_selected_model(
            'AXButton (Helium，选择模型) [id=tab_stop_model_selector custom_actions=["Helium"]}'
        )
        == "helium"
    )
    assert (
        extract_selected_model(
            'AXButton (Auto，选择模型) [id=tab_stop_model_selector custom_actions=["Auto"]}'
        )
        == "auto"
    )
    assert (
        extract_selected_model(
            "AXButton (Neon, Select model) [id=tab_stop_model_selector actions=[press]]"
        )
        == "neon"
    )
    assert extract_selected_model("AXButton (Allow) [actions=[press]]") is None


def test_downgrade_from_carbon_to_helium_refuses_approval(caplog: Any) -> None:
    windows = {"windows": [{"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 1200}}]}
    carbon_tree = _tree(
        "Gemini - Demo",
        'AXButton (Carbon，选择模型) [id=tab_stop_model_selector actions=[press] custom_actions=["Carbon"]}',
        with_card=False,
    )
    helium_tree = _tree(
        "Gemini - Demo",
        'AXButton (Helium，选择模型) [id=tab_stop_model_selector actions=[press] custom_actions=["Helium"]}',
        with_card=True,
    )
    backend = _FakeBackend(windows, [("s1", carbon_tree), ("s2", helium_tree)])
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)

    with caplog.at_level(logging.WARNING):
        first = approver.scan_and_approve_once()
        second = approver.scan_and_approve_once()

    assert first.actions == []
    assert second.actions == []
    assert backend.clicks == []
    assert "model_downgraded_to_helium" in second.skipped_reasons
    assert any(
        "Refusing auto-approval: conversation model unexpectedly downgraded "
        "from carbon to helium"
        in m
        for m in caplog.messages
    )


def test_manual_switch_back_to_neon_allows_approval_again() -> None:
    windows = {"windows": [{"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 1200}}]}
    t1 = _tree(
        "Gemini - Demo",
        'AXButton (Neon，选择模型) [id=tab_stop_model_selector actions=[press] custom_actions=["Neon"]}',
        with_card=False,
    )
    t2 = _tree(
        "Gemini - Demo",
        'AXButton (Helium，选择模型) [id=tab_stop_model_selector actions=[press] custom_actions=["Helium"]}',
        with_card=True,
    )
    t3 = _tree(
        "Gemini - Demo",
        'AXButton (Neon，选择模型) [id=tab_stop_model_selector actions=[press] custom_actions=["Neon"]}',
        with_card=True,
    )
    backend = _FakeBackend(windows, [("s1", t1), ("s2", t2), ("s3", t3)])
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)

    approver.scan_and_approve_once()
    blocked = approver.scan_and_approve_once()
    allowed = approver.scan_and_approve_once()

    assert blocked.actions == []
    assert "model_downgraded_to_helium" in blocked.skipped_reasons
    assert len(allowed.actions) == 1
    assert backend.clicks == ["s3:7"]


def test_conversation_started_on_helium_proceeds_normally() -> None:
    windows = {"windows": [{"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 1200}}]}
    helium_tree = _tree(
        "Gemini - Demo",
        'AXButton (Helium，选择模型) [id=tab_stop_model_selector actions=[press] custom_actions=["Helium"]}',
        with_card=True,
    )
    backend = _FakeBackend(windows, [("s1", helium_tree)])
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)

    res = approver.scan_and_approve_once()
    assert len(res.actions) == 1
    assert "model_downgraded_to_helium" not in res.skipped_reasons
    assert backend.clicks == ["s1:7"]


def test_tree_without_model_selector_and_guard_disabled() -> None:
    windows = {"windows": [{"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 1200}}]}
    no_selector = _tree("Gemini - Demo", None, with_card=True)
    backend = _FakeBackend(windows, [("s1", no_selector)])
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)
    res = approver.scan_and_approve_once()
    assert len(res.actions) == 1

    carbon_tree = _tree(
        "Gemini - Demo",
        'AXButton (Carbon，选择模型) [id=tab_stop_model_selector custom_actions=["Carbon"]}',
        with_card=False,
    )
    helium_tree = _tree(
        "Gemini - Demo",
        'AXButton (Helium，选择模型) [id=tab_stop_model_selector custom_actions=["Helium"]}',
        with_card=True,
    )
    backend2 = _FakeBackend(windows, [("s1", carbon_tree), ("s2", helium_tree)])
    approver2 = MacGeminiApprover(
        ApproverConfig(verify_dismissal=False, guard_model_downgrade=False),
        backend=backend2,
    )
    approver2.scan_and_approve_once()
    res2 = approver2.scan_and_approve_once()
    assert len(res2.actions) == 1
    assert backend2.clicks == ["s2:7"]


def test_generic_titles_do_not_cause_cross_conversation_downgrade_blocks() -> None:
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False))
    for generic in (
        "New Chat",
        "Gemini",
        "Google Gemini",
        "Untitled",
        "Chat",
        "  gemini - new chat  ",
        "Google Gemini: untitled",
        "   ",
    ):
        assert approver._conversation_keys(None, generic) == []

    assert approver._conversation_keys(None, "Gemini - Demo") == ["title:demo"]

    windows = {"windows": [{"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 1200}}]}
    conv1_carbon = _tree(
        "New Chat",
        'AXButton (Carbon，选择模型) [id=tab_stop_model_selector custom_actions=["Carbon"]}',
        with_card=False,
    )
    conv2_helium = _tree(
        "New Chat",
        'AXButton (Helium，选择模型) [id=tab_stop_model_selector custom_actions=["Helium"]}',
        with_card=True,
    )
    backend = _FakeBackend(windows, [("s1", conv1_carbon), ("s2", conv2_helium)])
    approver_scan = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)

    first = approver_scan.scan_and_approve_once()
    second = approver_scan.scan_and_approve_once()
    assert first.actions == []
    assert len(second.actions) == 1
    assert "model_downgraded_to_helium" not in second.skipped_reasons
    assert backend.clicks == ["s2:7"]


def test_query_and_cli_config_wiring() -> None:
    q_enabled = build_window_query(ApproverConfig(guard_model_downgrade=True), include_local=False)
    assert "tab_stop_model_selector" in q_enabled
    q_disabled = build_window_query(ApproverConfig(guard_model_downgrade=False), include_local=False)
    assert "tab_stop_model_selector" not in q_disabled

    parser = build_parser()
    args = parser.parse_args(["once", "--no-guard-model-downgrade"])
    cfg = _config_from_args(args, {})
    assert cfg.guard_model_downgrade is False


def test_downgraded_chat_without_card_emits_no_warning_or_skip(caplog: Any) -> None:
    windows = {"windows": [{"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 1200}}]}
    carbon_tree = _tree(
        "Gemini - Demo",
        'AXButton (Carbon，选择模型) [id=tab_stop_model_selector custom_actions=["Carbon"]}',
        with_card=False,
    )
    helium_no_card = _tree(
        "Gemini - Demo",
        'AXButton (Helium，选择模型) [id=tab_stop_model_selector custom_actions=["Helium"]}',
        with_card=False,
    )
    backend = _FakeBackend(windows, [("s1", carbon_tree), ("s2", helium_no_card)])
    approver = MacGeminiApprover(ApproverConfig(verify_dismissal=False), backend=backend)

    approver.scan_and_approve_once()
    with caplog.at_level(logging.WARNING):
        second = approver.scan_and_approve_once()

    assert second.actions == []
    assert "model_downgraded_to_helium" not in second.skipped_reasons
    assert not any("Refusing auto-approval" in m for m in caplog.messages)


def test_main_tab_and_sidebar_share_tracking_keys() -> None:
    windows = {"windows": [{"pid": 100, "window_id": 1, "layer": 0, "bounds": {"width": 1200}}]}
    # Scan 1: main tab has title "Demo" (no sidebar match -> active_chat_id=None, title key recorded)
    main_carbon = (
        '- [1] AXWindow "Gemini - Demo"\n'
        '  - [2] AXButton (Carbon，选择模型) [id=tab_stop_model_selector custom_actions=["Carbon"]]'
    )
    # Scan 2: active tab is another chat, sidebar row c_demo needs attention and matches title "Demo"
    other_main_no_card = (
        '- [1] AXWindow "Gemini - Other"\n'
        '  - [2] AXButton (Demo 需要注意) [id=sidebar.conversation.c_demo actions=[press]]\n'
        '  - [3] AXButton (Neon，选择模型) [id=tab_stop_model_selector custom_actions=["Neon"]]'
    )
    # Sidebar switch lands on c_demo with Helium + approval card -> refused via shared title key
    sidebar_helium_card = (
        '- [1] AXWindow "Gemini - Demo"\n'
        '  - [2] AXButton (Helium，选择模型) [id=tab_stop_model_selector custom_actions=["Helium"]]\n'
        '  - [3] AXGroup (Approve action)\n'
        '    - [4] AXStaticText (Allow access to folder on your machine)\n'
        '    - [5] AXButton (Cancel) [actions=[press]]\n'
        '    - [6] AXButton (Allow) [actions=[press]]'
    )
    backend = _FakeBackend(
        windows,
        [
            ("s1", main_carbon),
            ("s2", other_main_no_card),
            ("s3", sidebar_helium_card),
            ("s4", main_carbon),
        ],
    )
    approver = MacGeminiApprover(
        ApproverConfig(verify_dismissal=False, switch_delay_seconds=0.0, restore_tab=False),
        backend=backend,
    )
    approver.scan_and_approve_once()
    res = approver.scan_and_approve_once()
    assert res.actions == []
    assert backend.clicks == ["s2:2"]
    assert "model_downgraded_to_helium" in res.skipped_reasons

